"""Small transport adapters; the session/tool loop is provider independent.

Native assistant blocks are retained within a turn (including reasoning/signatures).
Completed turns use a portable transcript, allowing the next turn to change models.
"""
import json
import time

import httpx


class Provider:
    def __init__(self, profile, system, history, tools, emit):
        self.profile, self.emit = profile, emit
        self.wire = profile.get("wire_api", "chat_completions")
        self.system, self.tools = system, tools
        self.messages = list(history)
        self.input = [{"role": m["role"], "content": m["content"]} for m in history]

    def payload(self):
        p = self.profile
        base = {"model": p["model"]}
        if self.wire == "responses":
            base.update(instructions=self.system, input=self.input, store=False,
                        tools=[{"type": "function", **t, "strict": False} for t in self.tools])
            reasoning = {k: p[v] for k, v in (("effort", "reasoning_effort"), ("summary", "reasoning_summary")) if p.get(v)}
            if reasoning:
                base["reasoning"] = reasoning
                base["include"] = ["reasoning.encrypted_content"]
        elif self.wire == "anthropic_messages":
            base.update(system=self.system, messages=self.messages, max_tokens=p.get("max_output_tokens", 8192),
                        tools=[{"name": t["name"], "description": t["description"], "input_schema": t["parameters"]} for t in self.tools])
            if p.get("reasoning_effort"):
                base["output_config"] = {"effort": p["reasoning_effort"]}
                base["thinking"] = {"type": "adaptive", "display": "summarized"}
        elif self.wire == "chat_completions":
            base.update(messages=[{"role": "system", "content": self.system}, *self.messages],
                        tools=[{"type": "function", "function": t} for t in self.tools])
            if p.get("reasoning_effort"):
                base["reasoning_effort"] = p["reasoning_effort"]
            if p.get("chat_template_kwargs"):
                base["chat_template_kwargs"] = p["chat_template_kwargs"]
        else:
            raise ValueError("Unsupported wire_api")
        return base

    def step(self):
        suffix = {"responses": "responses", "anthropic_messages": "messages", "chat_completions": "chat/completions"}[self.wire]
        headers = {"Authorization": "Bearer " + self.profile["api_key"]}
        if self.wire == "anthropic_messages":
            headers.update({"x-api-key": self.profile["api_key"], "anthropic-version": "2023-06-01"})
        payload = self.payload()
        # Fail explicitly instead of silently dropping scientific context or tool pairs.
        if len(json.dumps(payload)) > int(self.profile.get("max_context_tokens") or 122000) * 2:
            raise RuntimeError("Context limit reached. Start a new analysis session; previous files and conversation remain available.")
        with httpx.Client(timeout=httpx.Timeout(120, connect=15), trust_env=False) as client:
            for attempt in range(3):
                response = client.post(self.profile["base_url"].rstrip("/") + "/" + suffix, headers=headers, json=payload)
                if response.status_code not in {429, 500, 502, 503, 504} or attempt == 2:
                    break
                self.emit("retry", {"status": response.status_code, "attempt": attempt + 1})
                time.sleep(2 ** attempt)
            if response.is_error:
                # Never echo provider error bodies: custom gateways can include request credentials.
                raise RuntimeError(f"Provider returned HTTP {response.status_code}")
            data = response.json()
        calls, text = [], []
        if self.wire == "responses":
            if data.get("status") in {"failed", "incomplete", "cancelled"} or data.get("error"):
                raise RuntimeError("Provider response did not complete")
            self.input.extend(data.get("output", []))
            for block in data.get("output", []):
                if block["type"] == "function_call":
                    calls.append({"id": block["call_id"], "name": block["name"], "arguments": block["arguments"]})
                elif block["type"] == "message":
                    text.extend(c["text"] for c in block.get("content", []) if c.get("type") == "output_text")
                elif block["type"] == "reasoning":
                    self.emit("thinking", {"text": "\n".join(c.get("text", "") for c in block.get("summary", []))})
        elif self.wire == "anthropic_messages":
            if data.get("stop_reason") == "max_tokens" or data.get("type") == "error":
                raise RuntimeError("Provider response did not complete")
            self.messages.append({"role": "assistant", "content": data.get("content", [])})
            for block in data.get("content", []):
                if block["type"] == "tool_use":
                    calls.append({"id": block["id"], "name": block["name"], "arguments": block["input"]})
                elif block["type"] == "text":
                    text.append(block["text"])
                elif block["type"] == "thinking":
                    self.emit("thinking", {"text": block.get("thinking", "")})
        else:
            choice = data["choices"][0]
            if choice.get("finish_reason") in {"length", "content_filter"}:
                raise RuntimeError("Provider response did not complete")
            message = choice["message"]
            self.messages.append(message)
            text.append(message.get("content") or "")
            for call in message.get("tool_calls", []):
                calls.append({"id": call["id"], "name": call["function"]["name"], "arguments": call["function"]["arguments"]})
            thinking = message.get("reasoning_content") or message.get("reasoning")
            if thinking:
                self.emit("thinking", {"text": str(thinking)})
        self.emit("usage", {"usage": data.get("usage", {})})
        return "\n".join(text), calls

    def results(self, results):
        if self.wire == "anthropic_messages":
            self.messages.append({"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": cid, "content": result} for cid, result in results]})
        else:
            for cid, result in results:
                if self.wire == "responses":
                    self.input.append({"type": "function_call_output", "call_id": cid, "output": result})
                else:
                    self.messages.append({"role": "tool", "tool_call_id": cid, "content": result})
