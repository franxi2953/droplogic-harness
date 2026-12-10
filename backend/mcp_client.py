from __future__ import annotations

import asyncio
import heapq
import json
import logging
import os
import sys
import threading
import time
import traceback
from contextlib import AsyncExitStack
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from mcp import ClientSession as SdkClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from anyio import BrokenResourceError, ClosedResourceError


class ClientSession(SdkClientSession):
    """A timed-out response must not close the session's receive loop.

    MCP 1.28 pops the response stream before awaiting delivery. If the caller
    times out during that await, it closes its stream; the resulting resource
    error otherwise ends the shared receive loop and all subsequent RPCs.
    Only discard delivery when that particular caller has closed its receiver.
    """

    async def _handle_response(self, message):
        response_id = self._normalize_request_id(message.message.root.id)
        stream = self._response_streams.get(response_id)
        try:
            await super()._handle_response(message)
        except (ClosedResourceError, BrokenResourceError):
            if stream is None or stream.statistics().open_receive_streams != 0:
                raise
            logging.getLogger(__name__).warning(
                "Discarded MCP response %s after its caller closed; session preserved",
                response_id,
            )


class PriorityMcpLock:
    def __init__(self) -> None:
        self._condition = asyncio.Condition()
        self._held = False
        self._waiters: list[tuple[int, int]] = []
        self._sequence = 0

    @asynccontextmanager
    async def priority(self, value: int):
        async with self._condition:
            self._sequence += 1
            ticket = (value, self._sequence)
            heapq.heappush(self._waiters, ticket)
            try:
                while self._held or self._waiters[0] != ticket:
                    await self._condition.wait()
                heapq.heappop(self._waiters)
                self._held = True
            except BaseException:
                if ticket in self._waiters:
                    self._waiters.remove(ticket)
                    heapq.heapify(self._waiters)
                    self._condition.notify_all()
                raise
        try:
            yield
        finally:
            async with self._condition:
                self._held = False
                self._condition.notify_all()

class McpStdioClient:
    def __init__(
        self,
        command: str,
        args: list[str],
        env: dict[str, str] | None = None,
        cwd: str | None = None,
        errlog_path: str | None = None,
    ):
        self.command = command
        self.args = args
        self.env = env or {}
        self.launch_env: dict[str, str] | None = None
        self.cwd = cwd
        self.errlog_path = errlog_path
        self.run_output_provider = None
        self._configured_run_output: tuple[str, str] | None = None
        self._call_stderr_path: str | None = None
        self._stack: AsyncExitStack | None = None
        self._session: ClientSession | None = None
        self._lifecycle_task: asyncio.Task | None = None
        self._stop_requested: asyncio.Event | None = None
        self._lock = asyncio.Lock()
        self._exclusive_call_lock = PriorityMcpLock()
        # A stdio ClientSession can remain non-None after its transport has
        # been closed.  Keep a small amount of connection telemetry so the
        # dashboard can distinguish a real start from stale-channel recovery.
        self._connection_generation = 0
        self._stale_transport_count = 0
        self._last_connection_event: dict[str, Any] | None = None
        self._last_lifecycle_event: dict[str, Any] | None = None
        self._restart_requires_explicit = False

    @property
    def running(self) -> bool:
        return self._session is not None

    @property
    def connection_generation(self) -> int:
        return self._connection_generation

    @property
    def stale_transport_count(self) -> int:
        return self._stale_transport_count

    def consume_connection_event(self) -> dict[str, Any] | None:
        event = self._last_connection_event
        self._last_connection_event = None
        return event

    @property
    def lifecycle_status(self) -> dict[str, Any] | None:
        return dict(self._last_lifecycle_event) if self._last_lifecycle_event else None

    @property
    def restart_requires_explicit(self) -> bool:
        return self._restart_requires_explicit

    def _record_lifecycle(self, event: str, **fields: Any) -> None:
        record = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "event": event,
            "command": self.command_line(),
            "connection_generation": self._connection_generation,
            **fields,
        }
        self._last_lifecycle_event = record
        if not self.errlog_path:
            return
        path = Path(self.errlog_path).with_name("mcp.lifecycle.jsonl")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=True, default=str) + "\n")
        except OSError:
            # Diagnostics must never prevent hardware access.
            pass

    def _forward_stderr(self, read_fd: int) -> None:
        """Route each stderr line to the run that owns the active MCP call."""
        with os.fdopen(read_fd, "rb") as stream:
            for raw in stream:
                text = raw.decode("utf-8", errors="replace")
                path = self._call_stderr_path or self.errlog_path
                try:
                    if path:
                        destination = Path(path)
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        self._rotate_log(destination)
                        with destination.open("a", encoding="utf-8") as log:
                            log.write(text)
                    else:
                        sys.stderr.write(text)
                except OSError:
                    # A diagnostic write must not interrupt hardware control.
                    pass

    @staticmethod
    def _rotate_log(path: Path, *, max_bytes: int = 32 * 1024 * 1024, backups: int = 3) -> None:
        try:
            if not path.is_file() or path.stat().st_size <= max_bytes:
                return
            oldest = path.with_name(f"{path.name}.{backups}")
            if oldest.exists():
                oldest.unlink()
            for index in range(backups - 1, 0, -1):
                source = path.with_name(f"{path.name}.{index}")
                if source.exists():
                    source.replace(path.with_name(f"{path.name}.{index + 1}"))
            path.replace(path.with_name(f"{path.name}.1"))
        except OSError:
            # Rotation failure is not a reason to stop MCP.
            pass

    @staticmethod
    def _is_closed_resource_error(error: BaseException) -> bool:
        """Recognise wrapped anyio/MCP closed transport exceptions."""
        current: BaseException | None = error
        seen: set[int] = set()
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            name = type(current).__name__
            module = type(current).__module__
            if name == "ClosedResourceError" or module.endswith(".streams.memory") and name == "ClosedResourceError":
                return True
            current = current.__cause__ or current.__context__
        return False

    async def _mark_stale_connection(self, error: BaseException, *, during: str) -> None:
        """Detach a dead transport without starting a replacement process.

        Starting a fresh DropLogic MCP process is not a transparent transport
        retry for BoxMini: its in-memory runtime has no knowledge of the
        loaded system, plan, or physical stage position.  Recovery therefore
        stops at recording the stale channel; the caller must explicitly
        decide how to restore/reinitialize hardware.
        """
        self._restart_requires_explicit = True
        # Persist before stop(): cleanup would otherwise label this as an
        # ordinary requested shutdown and hide the original transport failure.
        self._record_lifecycle(
            "transport_error", during=during,
            error_type=type(error).__name__, error=str(error),
            traceback="".join(traceback.format_exception(type(error), error, error.__traceback__))[-12000:],
        )
        close_error: BaseException | None = None
        try:
            await self.stop()
        except Exception as cleanup_error:
            close_error = cleanup_error
        self._stale_transport_count += 1
        self._last_connection_event = {
            "reason": "closed_resource",
            "during": during,
            "error_type": type(error).__name__,
            "error": str(error),
            "close_error": str(close_error) if close_error else None,
            "connection_generation": self._connection_generation,
            "stale_transport_count": self._stale_transport_count,
            "replacement_started": False,
        }

    def command_line(self) -> str:
        return " ".join([self.command, *self.args])

    async def start(self, *, explicit: bool = False) -> None:
        async with self._lock:
            if self._session is not None:
                return
            if self._restart_requires_explicit and not explicit:
                raise RuntimeError(
                    "MCP transport ended unexpectedly. Automatic restart is blocked because a "
                    "new process would lose the in-memory hardware state. Use the harness "
                    "Start MCP control to acknowledge and recover explicitly."
                )
            if self._lifecycle_task is not None and not self._lifecycle_task.done():
                raise RuntimeError("MCP lifecycle is still starting/stopping; wait for it before retrying.")
            ready = asyncio.get_running_loop().create_future()
            self._stop_requested = asyncio.Event()
            self._record_lifecycle("start_requested")
            self._lifecycle_task = asyncio.create_task(self._run_session(ready), name="dashboard-mcp-session")
            # Agent-turn cancellation must not cancel or inherit ownership of
            # the long-lived stdio task group.
            await asyncio.shield(ready)
            if (
                explicit
                and self._session is not None
                and self._lifecycle_task is not None
                and not self._lifecycle_task.done()
            ):
                self._restart_requires_explicit = False

    async def _run_session(self, ready: asyncio.Future) -> None:
        failure: BaseException | None = None
        try:
            env = os.environ.copy()
            env.update(self.env)
            self.launch_env = dict(self.env)
            params = StdioServerParameters(
                command=self.command,
                args=self.args,
                env=env,
                cwd=self.cwd,
            )
            stack = AsyncExitStack()
            errlog = sys.stderr
            if self.errlog_path:
                read_fd, write_fd = os.pipe()
                errlog = os.fdopen(write_fd, "w", encoding="utf-8", buffering=1)
                stack.callback(errlog.close)
                threading.Thread(target=self._forward_stderr, args=(read_fd,), daemon=True).start()
            async with stack:
                read, write = await stack.enter_async_context(stdio_client(params, errlog=errlog))
                if errlog is not sys.stderr:
                    # Only the child should keep the writer open, so its exit
                    # also ends the forwarding thread.
                    errlog.close()
                session = await stack.enter_async_context(ClientSession(read, write, read_timeout_seconds=None))
                await session.initialize()
                self._stack = stack
                self._session = session
                self._configured_run_output = None
                self._connection_generation += 1
                self._record_lifecycle("session_ready")
                ready.set_result(None)
                await self._stop_requested.wait()
        except BaseException as exc:
            failure = exc
            if not ready.done():
                ready.set_exception(exc)
            elif not isinstance(exc, asyncio.CancelledError):
                import logging
                logging.getLogger(__name__).exception("MCP session lifecycle failed")
        finally:
            requested = bool(self._stop_requested and self._stop_requested.is_set())
            if failure is None:
                reason = "requested" if requested else "transport_closed"
            elif isinstance(failure, asyncio.CancelledError):
                reason = "cancelled"
            else:
                reason = "failed"
            self._record_lifecycle(
                "session_ended",
                reason=reason,
                stop_requested=requested,
                error_type=type(failure).__name__ if failure else None,
                error=str(failure) if failure else None,
                traceback=(
                    "".join(traceback.format_exception(type(failure), failure, failure.__traceback__))[-12000:]
                    if failure and not isinstance(failure, asyncio.CancelledError)
                    else None
                ),
            )
            if not requested:
                self._restart_requires_explicit = True
            self._session = None
            self._configured_run_output = None
            self._stack = None

    async def stop(self) -> None:
        async with self._lock:
            if self._stop_requested is not None:
                self._stop_requested.set()
            if self._lifecycle_task is not None:
                await asyncio.shield(self._lifecycle_task)
            self._lifecycle_task = None
            self._stop_requested = None

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        *,
        read_timeout_seconds: float | None = None,
        exclusive: bool = False,
    ) -> Any:
        result, _ = await self.call_tool_timed(
            name,
            arguments,
            read_timeout_seconds=read_timeout_seconds,
            exclusive=exclusive,
        )
        return result

    async def call_tool_timed(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        *,
        read_timeout_seconds: float | None = None,
        exclusive: bool = False,
    ) -> tuple[Any, dict[str, float]]:
        if self._session is None:
            raise RuntimeError("MCP server is not running.")
        started = time.perf_counter()
        # Runtime tools redirect process-global stdout and access vendor
        # hardware libraries. Overlapping calls can corrupt the JSON-RPC
        # stream even when each individual tool is read-only.
        priority = 0 if name == "move_stage" else 10
        async with self._exclusive_call_lock.priority(priority):
            acquired = time.perf_counter()
            timeout = (
                timedelta(seconds=max(0.001, float(read_timeout_seconds)))
                if read_timeout_seconds is not None
                else None
            )
            try:
                if self.run_output_provider is not None:
                    self._call_stderr_path = str(Path(self.run_output_provider()[1]) / "mcp.stderr.log")
                if self.run_output_provider is not None and name not in {"configure_run_output", "move_stage"}:
                    destinations = tuple(self.run_output_provider())
                    if destinations != self._configured_run_output:
                        configured = await self._session.call_tool(
                            "configure_run_output",
                            {"captures": destinations[0], "logs": destinations[1]},
                            read_timeout_seconds=timedelta(seconds=15),
                        )
                        if getattr(configured, "isError", False):
                            raise RuntimeError(f"MCP rejected run output routing: {mcp_result_to_json(configured)}")
                        self._configured_run_output = destinations
                result = await self._session.call_tool(
                    name,
                    arguments or {},
                    read_timeout_seconds=timeout,
                )
            except Exception as error:
                if self._is_closed_resource_error(error):
                    # Never replay a stateful tool after an uncertain transport
                    # failure: it may already have reached the hardware. Detach
                    # the dead session and require an explicit recovery decision.
                    await self._mark_stale_connection(error, during=f"tool:{name}")
                raise RuntimeError(
                    f"MCP {name} failed: {type(error).__name__}: {str(error) or repr(error)}"
                ) from error
            finally:
                self._call_stderr_path = None
            finished = time.perf_counter()
        timing = {
            "mcp_lock_wait_seconds": round(max(0.0, acquired - started), 4),
            "mcp_call_seconds": round(max(0.0, finished - acquired), 4),
            "mcp_total_seconds": round(max(0.0, finished - started), 4),
        }
        return mcp_result_to_json(result), timing

    async def list_tools(self) -> Any:
        if self._session is None:
            raise RuntimeError("MCP server is not running.")
        async with self._exclusive_call_lock.priority(10):
            try:
                result = await self._session.list_tools()
            except Exception as first_error:
                if self._is_closed_resource_error(first_error):
                    await self._mark_stale_connection(first_error, during="list_tools")
                    raise RuntimeError(
                        "MCP tool catalog transport closed before the catalog was read. "
                        "No replacement MCP process was started because that would lose the "
                        "in-memory DropLogic/BoxMini state; inspect mcp.stderr.log and recover "
                        "the runtime explicitly before issuing hardware tools. "
                        f"error={type(first_error).__name__}({first_error!r})"
                    ) from first_error
                else:
                    # A transient catalog failure on an otherwise healthy
                    # session can still be retried without disturbing hardware.
                    await asyncio.sleep(0.1)
                    try:
                        result = await self._session.list_tools()
                    except Exception as retry_error:
                        raise RuntimeError(
                            "MCP tool catalog request failed twice; the MCP connection may be stale. "
                            f"first={type(first_error).__name__}({first_error!r}), "
                            f"retry={type(retry_error).__name__}({retry_error!r})"
                        ) from retry_error
        return mcp_result_to_json(result)


def mcp_result_to_json(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return mcp_result_to_json(value.model_dump(mode="json"))
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, list):
        return [mcp_result_to_json(item) for item in value]
    if isinstance(value, tuple):
        return [mcp_result_to_json(item) for item in value]
    if isinstance(value, dict):
        result = {str(key): mcp_result_to_json(item) for key, item in value.items()}
        structured = result.get("structuredContent")
        content = result.get("content")
        if structured is not None and isinstance(content, list):
            for item in content:
                if not isinstance(item, dict) or not isinstance(item.get("text"), str):
                    continue
                try:
                    if json.loads(item["text"]) == structured:
                        # The MCP envelope carried the same payload twice.  Keep
                        # content as the portable representation and remove the
                        # duplicate structured copy before it reaches events or
                        # model context.
                        result.pop("structuredContent", None)
                except (TypeError, ValueError, json.JSONDecodeError):
                    pass
                break
        return result
    return str(value)
