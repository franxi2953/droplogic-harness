"""Offline test fixture for the REAL CLI binaries; never proxies inference.

Returns one tool call followed by a final response. It tests transport/session
integration, not model intelligence or compatibility of a production gateway.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import uuid


class MockAPI:
    def __init__(self, command, stall=False):
        self.command, self.stall = command, stall
        self.requests = []
        self.issued_tool = False
        self.release = threading.Event()
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"data":[]}')

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                fixture.requests.append((self.path, body))
                if self.path.endswith("/count_tokens"):
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"input_tokens":100}')
                    return
                if fixture.stall:
                    fixture.release.wait(90)
                is_codex = self.path.endswith("/responses")
                tools = list(body.get("tools", []))
                for item in body.get("input", []):
                    if isinstance(item, dict) and item.get("type") == "additional_tools":
                        tools += item.get("tools", [])
                tool = next((t for t in tools if t.get("name") in {"exec_command", "shell", "shell_command", "Bash"}), None)
                if tool is None:
                    for namespace in tools:
                        if namespace.get("type") == "namespace" and namespace.get("name") == "functions":
                            tool = next(({**t, "namespace": "functions"} for t in namespace.get("tools", [])
                                         if t.get("name") == "exec"), None)
                call = tool and not fixture.issued_tool
                if call:
                    fixture.issued_tool = True
                events = fixture.codex(body, tool if call else None) if is_codex else fixture.claude(body, tool if call else None)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                try:
                    for event in events:
                        self.wfile.write(("event: " + event["type"] + "\ndata: " + json.dumps(event) + "\n\n").encode())
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"

    def codex(self, body, tool):
        ident = uuid.uuid4().hex
        if tool:
            name = tool["name"]
            args = {"cmd": self.command} if name == "exec_command" else {"command": self.command}
            if name == "shell":
                args = {"command": ["bash", "-lc", self.command]}
            output = [{"type": "function_call", "id": "fc_" + ident, "call_id": "call_" + ident,
                       "name": name, "arguments": json.dumps(args), "status": "completed"}]
            if tool.get("type") == "custom":
                output = [{"type": "custom_tool_call", "id": "ct_" + ident, "call_id": "call_" + ident,
                           "name": name, "namespace": tool["namespace"], "status": "completed",
                           "input": "text(await tools.exec_command(" + json.dumps({"cmd": self.command}) + "));"}]
        else:
            output = [{"type": "message", "id": "msg_" + ident, "role": "assistant", "status": "completed",
                       "content": [{"type": "output_text", "text": "Fixture analysis complete.", "annotations": []}]}]
        response = {"id": "resp_" + ident, "object": "response", "model": body["model"], "status": "completed", "output": output,
                    "usage": {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120,
                              "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}}}
        return [{"type": "response.created", "response": {**response, "status": "in_progress", "output": []}},
                {"type": "response.output_item.added", "output_index": 0, "item": output[0]},
                {"type": "response.output_item.done", "output_index": 0, "item": output[0]},
                {"type": "response.completed", "response": response}]

    def claude(self, body, tool):
        content = {"type": "tool_use", "id": "toolu_" + uuid.uuid4().hex, "name": tool["name"], "input": {}} if tool else {"type": "text", "text": ""}
        delta = {"type": "input_json_delta", "partial_json": json.dumps({"command": self.command})} if tool else {"type": "text_delta", "text": "Fixture analysis complete."}
        return [
            {"type": "message_start", "message": {"id": "msg_" + uuid.uuid4().hex, "type": "message", "role": "assistant",
              "model": body["model"], "content": [], "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 100, "output_tokens": 0}}},
            {"type": "content_block_start", "index": 0, "content_block": content},
            {"type": "content_block_delta", "index": 0, "delta": delta},
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": {"stop_reason": "tool_use" if tool else "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 20}},
            {"type": "message_stop"},
        ]

    def close(self):
        self.release.set()
        self.server.shutdown()
        self.server.server_close()
