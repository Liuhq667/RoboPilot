from .transport import ChatError, RequestNotSent
from .privacy import safe_text


def build_body(request, model, thinking, replay):
    inputs = []
    for index, message in enumerate(request["messages"]):
        if message.get("tool_calls"):
            items = replay.get(index, [])
            ids = [item["call_id"] for item in items if item["type"] == "function_call"]
            if ids != [call["id"] for call in message["tool_calls"]]:
                raise RequestNotSent("工具回执与本题的模型调用不匹配，请重新提问。")
            inputs.extend(items)
        elif message["role"] == "tool":
            inputs.append({"type": "function_call_output", "call_id": message["tool_call_id"],
                           "output": message["content"]})
        else:
            inputs.append({"role": message["role"], "content": message["content"]})

    normal = "none" if model.startswith(("gpt-6-luna", "gpt-6.1-terra")) else "low"
    body = {
        "model": model, "input": inputs, "store": False, "stream": False,
        "max_output_tokens": request["max_tokens"],
        "reasoning": {"effort": "high" if thinking else normal},
        "include": ["reasoning.encrypted_content"],
    }
    if "text_format" in request:
        body["text"] = {"format": request["text_format"]}
    if request.get("tools"):
        body["tools"] = [{"type": "function", "strict": False, **tool["function"]}
                         for tool in request["tools"]]
        body["tool_choice"] = request.get("tool_choice", "auto")
    return body


def unpack(response, key):
    if response.get("status") == "incomplete":
        raise ChatError("模型回复不完整，请核对输出上限及服务限制。")
    if response.get("error") or response.get("status") != "completed":
        raise ChatError("服务未正常完成回复，本轮已停止。")

    def text(value):
        if not safe_text(value, key):
            raise ChatError("模型返回了无效或敏感的字段，已停止。")
        return value

    items, calls, answers = [], [], []
    try:
        if not isinstance(response["output"], list):
            raise ValueError
        for item in response["output"]:
            kind = item["type"]
            keep = {"type": kind}
            if item.get("id"):
                keep["id"] = text(item["id"])
            if kind == "reasoning":
                keep["summary"] = []
                keep["encrypted_content"] = text(item["encrypted_content"])
            elif kind == "function_call":
                keep.update({k: text(item[k]) for k in ("call_id", "name", "arguments")})
                calls.append({"type": "function", "id": keep["call_id"],
                              "function": {"name": keep["name"], "arguments": keep["arguments"]}})
            elif kind == "message" and item["role"] == "assistant":
                keep.update(role="assistant", content=[], status="completed")
                phase = item.get("phase")
                if phase in ("commentary", "final_answer"):
                    keep["phase"] = phase
                for part in item["content"]:
                    if part["type"] != "output_text":
                        raise ChatError("服务未返回可显示的文本回复。")
                    value = text(part["text"])
                    keep["content"].append({"type": "output_text", "text": value, "annotations": []})
                    if phase != "commentary":
                        answers.append(value)
            else:
                raise ValueError
            items.append(keep)
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ChatError("未收到预期格式的 Responses 回复。") from None
    if calls:
        return {"role": "assistant", "content": None, "tool_calls": calls}, items
    answer = "\n".join(answers)
    if not answer.strip():
        raise ChatError("未收到可显示的最终回答。")
    return {"role": "assistant", "content": answer}, []
