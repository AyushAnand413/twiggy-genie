import json


def rpc(client, headers, method, params):
    """Inspect the wire response, including protocol errors and text-only content."""
    response = client.post(
        "/mcp",
        headers=headers
        | {
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-11-25",
        },
        json={"jsonrpc": "2.0", "id": 7, "method": method, "params": params},
        follow_redirects=False,
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    messages = [
        json.loads(line[5:])
        for line in response.text.splitlines()
        if line.startswith("data:") and line[5:].strip()
    ]
    return next(message for message in messages if message.get("id") == 7)
