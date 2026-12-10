"""A stand-in for `vllm serve`: OpenAI's chat completions on a port, answering with the
JSON in $FAKE_VLLM_ANSWER and echoing what it was asked in the usage counts. Run as a script."""

import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

port = int(sys.argv[1])
time.sleep(float(os.environ.get("FAKE_VLLM_DELAY", "0")))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args: object) -> None:
        pass

    def do_GET(self) -> None:
        self.send_response(200 if self.path == "/health" else 404)
        self.end_headers()

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert body["response_format"]["type"] == "json_schema"
        answer = {
            "choices": [
                {
                    "message": {"content": os.environ.get("FAKE_VLLM_ANSWER", "{}")},
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": len(body["messages"][1]["content"]),
                "completion_tokens": 7,
            },
        }
        data = json.dumps(answer).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
