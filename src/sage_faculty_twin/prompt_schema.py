"""Chat-only endpoint serialization. All outputs still pass through SAGE validators."""

import json
import re
from .chat_context import recall_only


def schema_prompt(payload):
    if "structured_outputs" in payload:
        raise ValueError("conflicting structured output constraints")
    if (payload.get("response_format") or {}).get("type") == "json_schema":
        payload = dict(payload, temperature=0.0)
        fmt = payload.pop("response_format")
        schema = fmt["json_schema"]["schema"]
        messages = list(payload["messages"])
        if messages[0]["role"] != "system":
            messages.insert(0, dict(role="system", content=""))
        messages[0] = dict(
            messages[0],
            content=messages[0]["content"]
            + "\nReturn only a single JSON object (no markdown) validating this schema:\n"
            + json.dumps(schema, ensure_ascii=False, separators=(",", ":")),
        )
        props = schema.get("properties", {})
        constants = {
            k: v["enum"][0] for k, v in props.items() if len(v.get("enum", [])) == 1
        }
        if fmt["json_schema"]["name"] == "interaction_intent":
            messages[-1] = dict(
                messages[-1],
                content=messages[-1]["content"]
                + '\n注意：对话记忆、回忆先前消息或复述本人的话属于私有上下文，不能用于网络搜索。此类请求的 web_intent 使用 {"need":"none","disclosure":"private","query":null,"local_only_span":null}，没有明确资料库要求时 knowledge_sources 与 source_directive 均为 null。不得把对话中的信息带入公开查询。',
            )
        if constants:
            suffix = (
                "\nOutput JSON only. Copy the following fixed fields exactly (including all characters), then complete all remaining fields per schema: "
                + json.dumps(constants, ensure_ascii=False)
            )
            if fmt["json_schema"]["name"] == "natural_answer":
                suffix += "\n请生成合法 JSON，paragraphs 为非空字符串数组。每段一个字符串；正文内用中文引号，禁止内嵌未转义的双引号或换行符。按要求直接回答，不要解释格式。"
            if fmt["json_schema"]["name"] == "answer_scope":
                suffix += "\n逐句检查是否有实际的过度概括。units 是按句子编号索引的对象，值仅允许具体反例或 null。不要复制原句。若没有符合原前提且能推翻泛化主张的具体反例，必须写 JSON null。"
            if "source_assessments" in props:
                spec = next(iter(props["source_assessments"]["properties"].values()))[
                    "properties"
                ]["selection"]
                direct = spec.get("anyOf", [spec])[0]
                required = direct["properties"]["requirements"]["required"]
                if len(required) > 1 or (
                    len(props["source_assessments"]["properties"]) == 1
                    and "knowledge:0" in props["source_assessments"]["properties"]
                ):
                    suffix += (
                        "\nFor direct sources the exact keys of requirements MUST be "
                        + json.dumps(required)
                        + ". Each value is a JSON object, e.g. {} for no supporting paragraphs. For background or irrelevant omit the requirements field entirely."
                    )
                suffix += (
                    "\nKeep studied_subject and established_relation under 30 words. Use exactly these source_assessments keys: "
                    + json.dumps(list(props["source_assessments"]["properties"]))
                    + ". Each value has studied_subject, established_relation and selection. For direct role, requirements map each required ID to an object of paragraph IDs mapped to true. Use {} for no support. Never use arrays. For allowed background/irrelevant roles, omit requirements."
                )
            if "units" in props and "items" in props["units"]:
                spec = props["units"]["items"].get("properties", {})
                if "checked_sources" in spec:
                    refs = spec["checked_sources"]["items"]["anyOf"]
                    allowed = {
                        r["properties"]["source_id"]["enum"][0]: r["properties"][
                            "block_ids"
                        ]["items"]["enum"]
                        for r in refs
                    }
                    suffix += (
                        '\nDo NOT output the text field. Each entry of units MUST contain only id (integer), verdict, checked_sources. checked_sources is an array of {"source_id":"<exact key>","block_ids":["p0"]}. Supported requires at least one checked reference. Select corresponding block IDs from this exact map only: '
                        + json.dumps(allowed, ensure_ascii=False)
                    )
            messages[-1] = dict(messages[-1], content=messages[-1]["content"] + suffix)
        payload["messages"] = messages
    return payload


def unique(pairs):
    if len(pairs) != len(dict(pairs)):
        raise ValueError("duplicate field")
    return dict(pairs)


def evidence(self, call, system, payload, **opts):
    fmt = opts["response_format"]["json_schema"]
    kind = fmt["name"]
    if kind == "natural_answer_audit":
        system += "\nOmit text from the output. Never include the answer sentence in a unit. Return only id, verdict and checked_sources for each unit."
    if kind == "evidence_coverage":
        system += "\nKeep each studied_subject and established_relation concise (one short clause). Emit a SINGLE object with all source IDs nested inside source_assessments. For each requirement, cite only necessary paragraph IDs. Never repeat an ID."
    if kind == "answer_scope":
        system += "\nOnly check scope. An exact quote of what this user said, or an attributed fact explicitly limited to supplied materials makes no universal claim. Do not speculate about altered conversation history, user identities or other evidence. If there is no concrete counterexample consistent with the ACTUAL premises, output JSON null for that unit (not a string explaining why it is correct)."
    if kind == "natural_answer":
        system += "\nAnswer in the language of the question. Honor literal formatting or recall requests directly with the requested original text and no preface. For a brief factual answer stay concise, attribute facts to their evidence, and avoid speculative extensions. Do not describe other unrelated sources."
    if kind == "natural_revision":
        system += "\nDo not repeat the rejected text. Correct each failed sentence once with a different, precise statement consistent with the supplied evidence. Never add paragraphs unless missing_requirement_ids is nonempty."
    if kind == "answer_scope":
        input_obj = json.loads(payload)
        input_obj["sentences_to_check"] = input_obj.pop("units")
        payload = json.dumps(input_obj, ensure_ascii=False)
        system += '\nAn output example for an attributed fact (sentence 0) and an absolute overclaim of speedup (sentence 1): {"digest":"<exact input digest>","units":{"0":null,"1":"An IO-bound workload spending no time in the optimized operator would see no speedup."}} Each value is a counterexample or null, NEVER the original sentence.'
    if kind in (
        "question_relation",
        "evidence_coverage",
        "coverage_relation",
    ) and recall_only(self.context):
        system += "\nFor a question asking what was previously said, the exact earlier utterance in this conversation can be direct evidence of its own wording, not of the truth of its claims. Compare the speaker, turn and requested words. Never infer missing text."
    if (
        kind in ("question_relation", "evidence_coverage", "coverage_relation")
        and re.search(r"wiki", self.request.question, re.I)
        and re.search(
            r"[A-Za-z]{2,}", re.sub("wiki", "", self.request.question, flags=re.I)
        )
    ):
        system += "\nWiki is the requested source, not the subject. Resolve project names in the context of this faculty lab. Use the exact source-specific definition, without assuming a different expansion or project based on outside knowledge. A request for brevity or answer format is a style instruction, not a separate factual premise. For a definition or purpose, an explicit source description of the named project and its functions can answer the question. Check the subject and evidence independently."
    if re.search("wiki", self.request.question, re.I):
        if kind in ("answer_scope", "natural_answer", "natural_revision", "natural_answer_audit"):
            system += "\nWiki refers to the local research group's Wiki. Resolve names in that scope. Do not replace its subjects with unrelated namesakes. Check every factual claim under that interpretation."
        if re.search("简答|简要|简短|简洁|一句话|简明|概括", self.request.question):
            if kind in ("natural_answer", "natural_revision"):
                system += "\n用户明确要求简答。只写一段一句话，尽量在 80 个汉字内，开头注明团队 Wiki，直接点明主题并覆盖所问要点。不要追加背景、架构细节、例子或其他同名项目。"

    data = call(system, payload, **opts)
    if kind == "natural_answer":
        try:
            obj = json.loads(data, object_pairs_hook=unique, strict=False)
            return json.dumps(obj, ensure_ascii=False)
        except ValueError:
            return call(
                system
                + " The previous serialization was malformed. Use only valid compact JSON. Escape string contents. No code fences.",
                payload,
                **dict(opts, namespace=opts["namespace"] + ":format"),
            )
    if kind == "evidence_coverage":
        try:
            return coverage_wire(data, fmt)
        except (TypeError, ValueError, KeyError, AttributeError):
            return data
    if kind == "natural_answer_audit":
        try:
            obj = json.loads(data, object_pairs_hook=unique)
            original = json.loads(payload)["units"]
            for row in obj["units"]:
                if "text" in row:
                    if row["text"] != original[row["id"]]["text"]:
                        return data
                    del row["text"]
            return json.dumps(obj, ensure_ascii=False)
        except (ValueError, KeyError, TypeError, IndexError):
            pass
    return data


def coverage_wire(text, fmt):
    # Read complete JSON fields individually. Some chat templates close
    # source_assessments after each member. Require the complete exact key set.
    schema = fmt["schema"]["properties"]
    decoder = json.JSONDecoder(object_pairs_hook=unique)
    s = text.strip()
    try:
        obj = decoder.decode(s)
    except json.JSONDecodeError:
        prefix = re.match(
            r'^\{\s*"digest"\s*:\s*("[a-f0-9]{64}")\s*,\s*"requested_relation"\s*:\s*("(?:\\.|[^"\\])*")\s*,\s*"source_assessments"\s*:\s*\{\s*',
            s,
        )
        if not prefix:
            raise ValueError("invalid coverage header")
        rows = {}
        obj = {
            "digest": json.loads(prefix[1]),
            "requested_relation": json.loads(prefix[2]),
            "source_assessments": rows,
        }
        s = s[prefix.end() :]
        while True:
            key, i = decoder.raw_decode(s)
            s = s[i:].lstrip()
            if not s.startswith(":") or key in rows:
                raise ValueError("invalid source key")
            s = s[1:].lstrip()
            rows[key], i = decoder.raw_decode(s)
            s = s[i:].strip()
            if re.fullmatch(r"\}(?:\s*\}){0,2}", s):
                break
            comma = re.match(r"^\}?\s*,\s*", s)
            if not comma:
                raise ValueError("invalid source delimiter")
            s = s[comma.end() :]
    rows = obj["source_assessments"]
    allowed = set(schema["source_assessments"]["properties"])
    for key in set(obj) - set(schema):
        if key not in allowed or key in rows:
            raise ValueError("unknown or duplicate source")
        rows[key] = obj.pop(key)
    if set(rows) != set(schema["source_assessments"]["properties"]):
        raise ValueError("source set mismatch")
    for row in rows.values():
        choice = row["selection"]
        if (
            choice.get("role") in ("background", "irrelevant")
            and isinstance(choice.get("requirements"), dict)
            and all(v == {} for v in choice["requirements"].values())
        ):
            del choice["requirements"]
    return json.dumps(obj, ensure_ascii=False)
