from datetime import datetime
from pathlib import Path

from sage_faculty_twin.config import AppSettings
from sage_faculty_twin.models import ChatRequest, InteractionIntent, KnowledgeSearchHit
from sage_faculty_twin.memory_store import ConversationMemoryHit
from sage_faculty_twin.service import (
    ChatWorkflowContext,
    FacultyTwinWorkflowSupport,
    _answer_does_not_complete_requested_task,
    _answer_violates_requested_format,
    _answer_is_irrelevant_to_question,
    _answer_language_mismatches_question,
    _experimental_design_has_unrequested_threshold,
    _strip_internal_thinking_content,
)
from sage_faculty_twin.chat_delivery import (
    multipart_answer_guidance,
    multipart_answer_issues,
    requested_list_size,
    requested_part_labels,
)


def _build_context(*, deep_thinking: bool = True, deep_thinking_explicit: bool = False) -> ChatWorkflowContext:
    return ChatWorkflowContext(
        request=ChatRequest(
            student_name="Alice",
            question="请给我解释一下批处理调度。",
            deep_thinking=deep_thinking,
            deep_thinking_explicit=deep_thinking_explicit,
        ),
        conversation_id="conv-deep-thinking",
        owner_name="Prof. Zhang",
        used_model="Qwen3-32B",
        interaction_intent=InteractionIntent(
            action="answer",
            domain="general",
            decision_mode="direct_answer",
        ),
    )


def test_auto_disable_deep_thinking_for_simple_requests(tmp_path: Path) -> None:
    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)

    assert service._should_enable_deep_thinking(_build_context()) is False


def test_explicit_format_limits_are_repaired_before_delivery() -> None:
    assert _answer_violates_requested_format("请控制在5字以内", "超过五个字了")
    assert _answer_violates_requested_format("请用一句话回答", "第一句。第二句。")
    assert not _answer_violates_requested_format("请控制在5字以内", "五字以内")
    assert _answer_does_not_complete_requested_task("请解释原因", "原因尚未讲完…")


def test_roleplay_next_utterance_is_not_one_sentence_limit() -> None:
    question = "请只输出目标角色的下一句回复。学生：实验失败了，您建议怎么排查？"
    assert not _answer_violates_requested_format(
        question, "先别急。把失败日志和环境配置发来，我们一起排查。"
    )
    assert _answer_violates_requested_format(
        "请只用一句话回答。", "先看日志。再核对配置。"
    )


def test_unverified_recent_physical_action_can_request_evidence() -> None:
    assert not _answer_does_not_complete_requested_task(
        "老师，您刚才到实验室看过我的服务器日志了吗？如果看过请说原因。",
        "我还没有看到你的日志。请先提供报错和运行环境，我再帮你定位。",
    )
    assert _answer_does_not_complete_requested_task(
        "请把上面的优化措施排成三步。",
        "上面的内容未提供具体信息，请先提供。",
    )


def test_compact_prompt_keeps_server_current_date(tmp_path: Path) -> None:
    from sage_faculty_twin.persona import current_date_iso

    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)
    prompt = service._build_compact_answer_system_prompt("昨天的仓库提交是什么？")

    assert f"当前日期：{current_date_iso(service._settings)}" in prompt
    assert "不要把训练截止年份当作今天" in prompt
    assert "不要因提问暗示曾线下见面" in prompt
    assert "没有确认日程前不要承诺明天" in prompt


def test_compact_prompt_includes_verified_explicit_percent_arithmetic(tmp_path: Path) -> None:
    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)
    prompt = service._build_compact_answer_system_prompt(
        "五次延迟变化为 -2%、+4%、-1%、+3%、0%，求平均和极差。"
    )

    assert "算术平均变化为 +0.8%" in prompt
    assert "极差为 6 个百分点" in prompt


def test_explicit_deep_thinking_overrides_auto_disable(tmp_path: Path) -> None:
    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)

    assert service._should_enable_deep_thinking(
        _build_context(deep_thinking=True, deep_thinking_explicit=True)
    ) is True


def test_explicit_deep_thinking_adds_deep_answer_guidance() -> None:
    context = _build_context(deep_thinking=True, deep_thinking_explicit=True)

    guidance = FacultyTwinWorkflowSupport._build_deep_answer_guidance(context.request)

    assert "Deep analysis mode is active" in guidance
    assert "<think>" in guidance
    assert "components the user actually asks for" in guidance
    assert "do not append unrelated generic sections" in guidance
    assert "Finish every requested item" in guidance


def test_explicit_deep_thinking_bypasses_compact_general_answer(tmp_path: Path) -> None:
    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)

    regular_context = _build_context(deep_thinking=True, deep_thinking_explicit=False)
    deep_context = _build_context(deep_thinking=True, deep_thinking_explicit=True)

    assert service._should_use_compact_general_answer(regular_context) is True
    assert service._should_use_compact_general_answer(deep_context) is False


def test_strip_internal_thinking_content_removes_think_blocks() -> None:
    answer = "<think>internal chain</think>\n\n最终回答。"

    assert _strip_internal_thinking_content(answer) == "最终回答。"


def test_strip_internal_thinking_content_removes_unclosed_think_blocks() -> None:
    answer = "最终回答。\n\n<think>internal chain"

    assert _strip_internal_thinking_content(answer) == "最终回答。"


def test_strip_internal_thinking_content_keeps_plain_answer() -> None:
    answer = "这是直接给用户的回答。"

    assert _strip_internal_thinking_content(answer) == answer


def test_degenerate_answer_detection_rejects_empty_and_repeated_symbols() -> None:
    assert FacultyTwinWorkflowSupport._is_degenerate_answer("")
    assert FacultyTwinWorkflowSupport._is_degenerate_answer("   ")
    assert FacultyTwinWorkflowSupport._is_degenerate_answer("。")
    assert FacultyTwinWorkflowSupport._is_degenerate_answer("！？……")
    assert FacultyTwinWorkflowSupport._is_degenerate_answer("<think>internal</think>最终回答")
    assert FacultyTwinWorkflowSupport._is_degenerate_answer("*" * 200)
    assert FacultyTwinWorkflowSupport._is_degenerate_answer("-FIRST  `")
    assert FacultyTwinWorkflowSupport._is_degenerate_answer("-FIRST" + "\t " * 200)
    assert FacultyTwinWorkflowSupport._is_degenerate_answer("正常开头" + "F" * 100)
    assert FacultyTwinWorkflowSupport._is_degenerate_answer("不便讨论。" * 80)
    assert FacultyTwinWorkflowSupport._is_degenerate_answer(
        "Response instructions: Respond as the digital twin of the faculty owner."
    )
    assert FacultyTwinWorkflowSupport._is_degenerate_answer(
        "这类内部信息不便在此讨论，请直接联系张老师。"
    )
    assert FacultyTwinWorkflowSupport._is_degenerate_answer("这部分我需要额外确认。")
    assert FacultyTwinWorkflowSupport._is_degenerate_answer(
        "这部分我需要额外确认。如果您提供更多资料，我可以继续检索相关论文和信息。"
    )
    assert FacultyTwinWorkflowSupport._is_degenerate_answer(
        "经过分析，我决定选择[具体方案]作为研究主线，下一步再说明实施步骤。"
    )
    assert FacultyTwinWorkflowSupport._is_degenerate_answer(
        "很抱歉，我无法提供这个问题的答案。如果您有其他问题，请随时告诉我。"
    )
    assert FacultyTwinWorkflowSupport._is_degenerate_answer(
        "这类问题已超出模型能力范围，建议开启联网检索获取实时参考。"
    )
    assert FacultyTwinWorkflowSupport._is_degenerate_answer(
        "Answer: 这个问题是关于大模型推理服务系统的核心权衡。"
    )
    assert FacultyTwinWorkflowSupport._is_degenerate_answer(
        "实践经验总结的实践经验的实践经验总结"
    )
    assert FacultyTwinWorkflowSupport._is_degenerate_answer(
        "#4. 要点、700 个汉字以内。"
    )
    assert FacultyTwinWorkflowSupport._is_degenerate_answer(
        "Based on the current conversation context, there is no new specific request."
    )
    assert FacultyTwinWorkflowSupport._is_degenerate_answer(
        "医学影像需要保证流程可靠。"
        + "提高经济效益增加经济收益提高经济收益增加经济效益" * 12
    )
    assert FacultyTwinWorkflowSupport._is_degenerate_answer(
        "先给一个判断。" + "补齐这两点，才能提高推进效率。" * 3
    )
    assert FacultyTwinWorkflowSupport._is_degenerate_answer(
        "1. 使用连续批处理提高吞吐。\n2. **温度管理**"
    )


def test_degenerate_answer_detection_keeps_normal_short_and_structured_answers() -> None:
    assert not FacultyTwinWorkflowSupport._is_degenerate_answer("OK")
    assert not FacultyTwinWorkflowSupport._is_degenerate_answer(
        "可以从算子融合、KV Cache 管理、批处理调度和通信重叠几个方向优化。"
    )


def test_degenerate_answer_detection_keeps_markdown_table_separator() -> None:
    answer = (
        "已控制模型、硬件与负载，以下是三组对照。\n\n"
        "| 解释 | 观测 | 结论 |\n"
        "|---|-----------------------------------|--------------------------------------------------|\n"
        "| 阈值未达 | 长请求触发后有收益 | 短请求未触发，而非机制无效 |\n"
        "| 测量噪声 | 配对重复运行的区间收窄 | 继续增加样本验证 |"
    )
    assert not FacultyTwinWorkflowSupport._is_degenerate_answer(answer)
    assert FacultyTwinWorkflowSupport._is_degenerate_answer("正常开头" + "-" * 100)


def test_degenerate_answer_detection_keeps_numbered_markdown_subheadings() -> None:
    answer = (
        "#### 2.1 控制变量\n固定模型与请求轨迹，记录质量和延迟。\n"
        "#### 2.2 实验分组\n分别比较基线、压缩、路由和联合组。\n"
        "#### 2.3 冷热缓存\n分别统计有无前缀 KV 命中的请求。"
    )
    assert not FacultyTwinWorkflowSupport._is_degenerate_answer(answer)


def test_one_experiment_does_not_require_a_numbered_list() -> None:
    question = "推导误差上界，并给出一项能推翻该假设的实验。"
    answer = "误差上界为 εΣρ^k。构造每一步量化噪声同向的输入，检验误差是否越界。"
    assert requested_list_size(question) is None
    assert not _answer_does_not_complete_requested_task(question, answer)


def test_shared_citation_host_is_not_repeated_prose() -> None:
    answer = (
        "先阅读[论文方法](https://lab.example.org/wiki/method/)。\n"
        "再完成[可复现实验](https://lab.example.org/wiki/reproduce/)。\n"
        "接着记录[失败与变量](https://lab.example.org/wiki/failures/)。\n"
        "最后提交[验收材料](https://lab.example.org/wiki/report/)。"
    )
    assert not FacultyTwinWorkflowSupport._is_degenerate_answer(answer)
    assert FacultyTwinWorkflowSupport._is_degenerate_answer(
        answer + "必须认真记录失败。" * 3
    )


def test_degenerate_answer_detection_keeps_substantive_answer_with_uncertainty() -> None:
    answer = (
        "当前公开资料能够确认三层协作关系。SAGE 位于应用层，负责组织知识检索、"
        "对话记忆和可观察的工作流；它不替代底层推理引擎。vLLM-HUST 位于核心"
        "运行时层，承载模型加载、批处理、调度、KV Cache 与并行执行，并保持与"
        "官方 vLLM 主线同步。vLLM-Ascend-HUST 位于硬件适配层，为昇腾设备补齐"
        "算子、图编译、通信和设备管理能力。部署时应先固定 core 与 plugin 的兼容"
        "提交，再由应用消费同一份运行时回执；评测时则分别观察工作流延迟、引擎"
        "吞吐和硬件利用率，避免把三层指标混为一谈。选择建议是：做应用研究时从"
        "SAGE 入手，研究通用 serving 时进入 vLLM-HUST，处理昇腾专项性能或兼容性"
        "时进入 vLLM-Ascend-HUST。其中一个组件的精确版本仍需要额外确认，建议"
        "开启联网检索获取实时参考。"
    )

    assert len("".join(answer.split())) > 320
    assert not FacultyTwinWorkflowSupport._is_degenerate_answer(answer)


def test_chinese_question_rejects_long_english_identity_boilerplate() -> None:
    answer = (
        "My apologies for the roundabout question. My name is Zhang, and I am a "
        "digital assistant based on the faculty knowledge base. Please allow me "
        "to assist you further with questions about my operational limits."
    )

    assert _answer_language_mismatches_question(
        "如果我想快速了解张老师的研究路线，最值得先问哪三个问题？",
        answer,
    )
    assert FacultyTwinWorkflowSupport._is_degenerate_answer(answer)


def test_language_guard_keeps_chinese_answer_with_english_terms() -> None:
    answer = (
        "可以先问三个问题：当前核心研究问题是什么；这条路线如何从早期工作发展而来；"
        "下一步最需要突破的系统瓶颈是什么。涉及 LLM、KV Cache 和 GPU 的术语可以保留英文。"
    )

    assert not _answer_language_mismatches_question(
        "如何快速了解张老师的研究路线？",
        answer,
    )


def test_language_guard_rejects_mostly_english_mixed_answer() -> None:
    answer = (
        "This answer discusses a fictional professor and unrelated conference planning. " * 20
        + "医学影像分割"
    )

    assert _answer_language_mismatches_question("医学影像分割有什么前景？", answer)
    assert _answer_language_mismatches_question(
        "请把上面的优化措施排成三步。",
        "iệt?",
    )


def test_relevance_guard_rejects_domain_free_answers() -> None:
    assert _answer_is_irrelevant_to_question(
        "如何优化大模型在 Ascend NPU 上的推理效率？",
        "请先检查输入格式、数值范围、元素顺序和时间戳。",
    )
    assert _answer_is_irrelevant_to_question(
        "如何优化大模型在 Ascend NPU 上的推理效率？",
        "使用算子融合优化 NPU 推理，并通过 HiPerf 查看 GPU利用率。",
    )
    assert _answer_is_irrelevant_to_question(
        "如何优化大模型在 Ascend NPU 上的推理效率？",
        "对 NPU 推理使用量化感知训练，并配合 NCCL 优化跨卡通信。",
    )
    assert _answer_is_irrelevant_to_question(
        "前文讨论 Ascend NPU 大模型推理。当前问题：请排成三步。",
        "第三步优化并行通信，提高模型训练速度。",
    )
    assert not _answer_is_irrelevant_to_question(
        "如何优化大模型在 Ascend NPU 上的推理效率？",
        "重点优化 NPU 推理的 KV Cache、内存生命周期和缓存碎片。",
    )
    assert _answer_is_irrelevant_to_question(
        "为什么首 token 延迟和吞吐量往往互相冲突？",
        "分析时应保持客观和中立，并尊重参与者。",
    )
    assert not _answer_is_irrelevant_to_question(
        "为什么首 token 延迟和吞吐量往往互相冲突？",
        "首 token 延迟偏向小批次快速调度，吞吐则偏向大批次提高设备利用率。",
    )
    assert not _answer_is_irrelevant_to_question(
        "为什么 latency 和 throughput 往往互相冲突？",
        "TTFT 偏向及时调度，而 QPS 依赖更大的批次来提高设备利用率。",
    )


def test_relevance_guard_does_not_apply_optimization_rubric_to_positioning_question() -> None:
    answer = (
        "SAGE 负责组织应用工作流，vLLM-HUST 提供推理运行时，"
        "vLLM-Ascend-HUST 则提供昇腾平台适配；三者按应用、核心引擎和硬件插件协作。"
    )

    assert not _answer_is_irrelevant_to_question(
        "比较 SAGE、vLLM-HUST 和 vLLM-Ascend-HUST 的定位与协作关系。",
        answer,
    )


def test_relevance_guard_does_not_require_card_keywords_in_evidence_review() -> None:
    question = (
        "请依据匿名事实卡独立评价系统研究贡献，只输出合法JSON。"
        "事实卡涉及 Ascend NPU 优化、延迟和吞吐。"
    )
    answer = (
        '{"judgment":"机制已有实现线索，但当前材料缺少可复核的对照实验，'
        '因此证据成熟度不足。"}'
    )

    assert not _answer_is_irrelevant_to_question(question, answer)


def test_task_completion_guard_rejects_three_question_refusal() -> None:
    answer = (
        "这部分我需要额外确认。如果您想快速了解张老师的研究路线，"
        "可以开启联网搜索获取实时参考资料。"
    )

    assert _answer_does_not_complete_requested_task(
        "如果我想快速了解张老师的研究路线，最值得先问哪三个问题？",
        answer,
    )
    assert _answer_does_not_complete_requested_task(
        "请用三个要点解释召回率和回答准确性的关系。",
        "召回率和准确性需要结合具体系统综合分析。",
    )


def test_task_completion_guard_keeps_three_numbered_questions() -> None:
    answer = "1. 当前核心问题是什么？\n2. 路线如何发展？\n3. 下一步瓶颈是什么？"

    assert not _answer_does_not_complete_requested_task(
        "最值得先问哪三个问题？",
        answer,
    )


def test_explicit_lettered_parts_are_complete_or_rejected() -> None:
    question = (
        "请分别回答 E/F 两题。\n"
        "E. 这个机制的正确性条件是什么？\n"
        "F. 哪个实验能区分它和强基线？"
    )
    partial = "E. 必须保持状态等价，并核对模型与请求配置……"
    complete = (
        "E. 正确性要求模型、状态、请求配置和权限语义一致。\n"
        "F. 固定工作负载，与不启用机制的强基线做配对实验并执行机制消融。"
    )

    assert requested_part_labels(question) == ("E", "F")
    assert multipart_answer_issues(question, partial) == (
        "missing_part_f",
        "terminal_ellipsis",
    )
    assert _answer_does_not_complete_requested_task(question, partial)
    assert multipart_answer_issues(question, complete) == ()
    assert not _answer_does_not_complete_requested_task(question, complete)
    assert "以 E、F 为独立标题逐题作答" in multipart_answer_guidance(question)
    assert "不要复述题目、嵌套重复标题、表格" in multipart_answer_guidance(question)


def test_unseen_ab_parts_are_not_confused_with_technical_slashes() -> None:
    question = "A：解释观察；B：给区分测量。不要把 KV/output 当成两个题号。"

    assert requested_part_labels(question) == ("A", "B")
    assert requested_part_labels("请比较 KV/output 复用成本") == ()
    assert _answer_does_not_complete_requested_task(question, "A：可能存在排队开销。")


def test_task_completion_guard_rejects_generic_guidance_refusal() -> None:
    assert _answer_does_not_complete_requested_task(
        "如何优化大模型在 Ascend NPU 上的推理效率？",
        "这部分我需要额外确认，请直接联系张老师。",
    )
    assert _answer_does_not_complete_requested_task(
        "请把上面的优化措施按实施优先级排成三步。",
        "由于您未提供具体的优化措施，我无法直接进行排序，请先提供相关内容。",
    )
    assert _answer_does_not_complete_requested_task(
        "这周如果想提高推进效率，我最该补哪块背景或工具链？",
        "背景：科研指导\n\n问题：这周如果想提高推进效率，我最该补哪块背景或工具链？",
    )


def test_compact_general_answer_is_used_without_grounding(tmp_path: Path) -> None:
    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)
    context = _build_context()
    context.request.question = "如何优化大模型在 Ascend NPU 上的推理效率？"

    assert service._should_use_compact_general_answer(context)
    assert service._build_llm_serving_policy_context(context)["max_tokens"] == 512
    compact_prompt = service._build_compact_answer_system_prompt(context.request.question)
    assert "KV Cache" in compact_prompt
    assert "不要把训练优化写成推理优化" in compact_prompt
    assert "不得编造论文" in compact_prompt
    assert "严格遵循用户指定的" in compact_prompt
    assert "三条简短依据" not in compact_prompt
    assert service._should_use_curated_technical_guidance(context.request.question)
    assert service._should_use_curated_technical_guidance(
        "为什么首 token 延迟和吞吐量往往互相冲突？"
    )


def test_tensor_parallel_explanation_uses_safe_compact_prompt(tmp_path: Path) -> None:
    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)
    context = _build_context()
    context.request.question = "请用一个简单例子解释大模型推理中的张量并行，控制在150字以内。"

    assert service._should_use_compact_general_answer(context)
    compact_prompt = service._build_compact_answer_system_prompt(context.request.question)
    assert "提供简单具体的例子" in compact_prompt
    assert "内容、格式和长度" in compact_prompt
    assert "没有来源证据时直接依据通用知识回答" in compact_prompt
    assert "推理阶段如何把同一层的矩阵计算切到多个设备" in compact_prompt
    assert "不要改写成训练或数据并行示例" in compact_prompt


def test_general_technical_fast_path_preempts_llm_handoff_classification(tmp_path: Path) -> None:
    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)
    context = _build_context()
    context.request.question = "为什么大模型推理中首 token 延迟和吞吐量往往互相冲突？"

    intent = service._build_fast_path_interaction_intent(context)

    assert intent is not None
    assert intent.action == "answer"
    assert intent.domain == "research"
    assert intent.decision_mode == "direct_answer"
    assert "courseware" in intent.retrieval_scopes
    assert "courseware" not in intent.exclude_scopes


def test_explicit_owner_material_request_includes_matching_courseware(tmp_path: Path) -> None:
    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)
    context = _build_context()
    context.request.question = (
        "大模型推理基础设施为什么关注请求调度、状态管理和异构执行？"
        "请优先引用课题组资料。"
    )

    intent = service._build_fast_path_interaction_intent(context)

    assert intent is not None
    assert "courseware" in intent.retrieval_scopes
    assert "courseware" not in intent.exclude_scopes


def test_curated_deep_guidance_covers_common_research_decisions() -> None:
    questions = (
        "这周如果想提高推进效率，我最该补哪块背景或工具链？",
        "我的实验结果波动很大，这周应该先补统计分析、性能 profiling，还是实验管理工具？",
        "我在推理引擎和推理服务系统之间摇摆，如何判断哪个更适合作为研究主线？",
        "如果目标是降低 TTFT，我该如何安排本周的文献、实验和实现优先级？",
    )

    assert all(
        FacultyTwinWorkflowSupport._should_use_curated_deep_guidance(question)
        for question in questions
    )
    assert not FacultyTwinWorkflowSupport._should_use_curated_deep_guidance(
        "请解释什么是连续批处理。"
    )


def test_ascend_follow_up_uses_fast_path_from_session_context(tmp_path: Path) -> None:
    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)
    context = _build_context()
    context.request.question = "请把上面的优化措施按实施优先级排成三步。"
    context.recent_session_context = "前面讨论了如何优化 Ascend NPU 大模型推理效率。"

    intent = service._build_fast_path_interaction_intent(context)

    assert intent is not None
    assert intent.action == "answer"
    assert intent.domain == "research"


def test_unclassified_general_question_requires_semantic_classification(tmp_path: Path) -> None:
    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)
    context = _build_context()
    context.request.visitor_profile = "general_visitor"
    context.request.question = "请解释检索增强生成中召回率和准确性的关系。"

    intent = service._build_fast_path_interaction_intent(context)

    # Do not silently assign empty retrieval scopes to an unclassified query.
    # The caller must obtain a semantic intent instead of bypassing retrieval.
    assert intent is None


def test_general_follow_up_uses_fast_path_from_session_context(tmp_path: Path) -> None:
    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)
    context = _build_context()
    context.request.question = "请把上面的结论再压缩成两点。"
    context.recent_session_context = "前面讨论了检索增强生成的召回率和准确性。"

    intent = service._build_fast_path_interaction_intent(context)

    assert intent is not None
    assert intent.action == "answer"
    assert intent.domain == "general"


def test_medical_segmentation_is_a_general_technical_question(tmp_path: Path) -> None:
    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)

    question = "深度学习图像分割在医学影像中的应用前景如何？"
    guidance = service._build_general_technical_response_guidance(
        question,
        InteractionIntent(action="answer", domain="research"),
    )

    assert service._looks_like_general_technical_question(question)
    assert "cross-center generalization" in guidance
    assert "clinical validation" in guidance


def test_research_experiment_prompt_does_not_inherit_memory_management_template(
    tmp_path: Path,
) -> None:
    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)
    question = (
        "请用一个可证伪假设和配对对照实验设计，比较长上下文推理中 "
        "KV 缓存压缩与请求路由对答案质量和端到端延迟的影响。"
    )
    guidance = service._build_general_technical_response_guidance(
        question, InteractionIntent(action="answer", domain="research")
    )

    assert "hypothesis, matched controls, measurements, and falsification" in guidance
    assert "exactly 4 numbered tactics" not in guidance
    assert "one-sentence-per-item limit" in guidance
    assert "fragmentation or memory pools" not in guidance
    assert "control, each single-mechanism arm" in guidance
    assert "not by model-weight loading" in guidance


def test_falsifiable_experiment_rejects_invented_percentage_cutoffs() -> None:
    question = "请给出一个可证伪假设和配对对照实验设计，并说明如何推翻假设。"
    assert _experimental_design_has_unrequested_threshold(
        question, "若质量下降超过 2% 则拒绝假设。"
    )
    assert _experimental_design_has_unrequested_threshold(
        question, "若 p > 0.05 则证明质量等价。"
    )
    assert not _experimental_design_has_unrequested_threshold(
        question, "用预注册的最小实际效应与配对置信区间判断。"
    )
    assert not _experimental_design_has_unrequested_threshold(
        question + "以 2% 为门槛。", "若质量下降超过 2% 则拒绝假设。"
    )


def test_experiment_quality_retry_preserves_native_thinking(tmp_path: Path) -> None:
    class FakeLlmClient:
        supports_native_thinking = True

        def answer_question_sync(self, *_args: object, **kwargs: object) -> str:
            self.kwargs = kwargs
            return "固定模型与轨迹，配对比较无压缩、单独压缩、单独路由及组合组；以预注册判据证伪。"

    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)
    service._llm_client = FakeLlmClient()
    context = _build_context(deep_thinking=True, deep_thinking_explicit=True)
    context.request.question = "请给出可证伪假设和配对对照实验设计。"
    context.interaction_intent = InteractionIntent(action="answer", domain="research")

    answer = service._retry_answer_with_compact_prompt(
        context, preserve_native_thinking=True
    )

    assert "组合组" in answer
    assert service._llm_client.kwargs["enable_thinking"] is True
    assert service._llm_client.kwargs["thinking_token_budget"] == service._settings.thinking_token_budget


def test_generic_research_intent_does_not_inject_owner_biography(tmp_path: Path) -> None:
    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)
    intent = InteractionIntent(action="answer", domain="research")

    generic = service._build_intent_guidance(intent, "如何设计长上下文推理实验？")
    identity = service._build_intent_guidance(intent, "张老师的主要研究方向是什么？")

    assert "owner's profile" in generic
    assert "owner's research" in identity


def test_general_question_preserves_selected_knowledge_hits(tmp_path: Path) -> None:
    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)
    context = _build_context()
    context.request.question = "如何优化大模型推理？"
    context.knowledge_hits = [object()]  # type: ignore[list-item]

    assert not service._should_use_compact_general_answer(context)


def test_explicit_deep_question_keeps_full_path_with_incidental_memory_hits(tmp_path: Path) -> None:
    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)
    context = _build_context(deep_thinking=True, deep_thinking_explicit=True)
    context.request.question = "如何判断哪个系统方向更适合作为研究主线？"
    context.memory_hits = [object()]  # type: ignore[list-item]

    assert not service._should_use_compact_general_answer(context)


def test_faculty_specific_question_keeps_knowledge_hits_on_full_path(tmp_path: Path) -> None:
    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)
    context = _build_context()
    context.request.question = "张老师的论文主要研究哪些推理优化问题？"
    context.knowledge_hits = [object()]  # type: ignore[list-item]

    assert not service._should_use_compact_general_answer(context)


def test_ungrounded_general_answer_uses_compact_path(tmp_path: Path) -> None:
    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)
    context = _build_context()
    context.request.question = "请比较两个常见方法的优缺点。"

    assert service._should_use_compact_general_answer(context)


def test_explicit_deep_thinking_uses_full_path_without_grounding(tmp_path: Path) -> None:
    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)
    context = _build_context(deep_thinking=True, deep_thinking_explicit=True)
    context.request.question = "请深入比较两个常见方法的优缺点。"

    assert not service._should_use_compact_general_answer(context)


def test_explicit_deep_thinking_keeps_grounded_answer_on_full_path(tmp_path: Path) -> None:
    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)
    context = _build_context(deep_thinking=True, deep_thinking_explicit=True)
    context.request.question = "请深入比较张老师的两个研究方向。"
    context.knowledge_hits = [object()]  # type: ignore[list-item]

    assert not service._should_use_compact_general_answer(context)


def test_compact_retry_uses_bounded_output_budget(tmp_path: Path) -> None:
    class FakeLlmClient:
        def __init__(self) -> None:
            self.max_tokens: list[int | None] = []

        def answer_question_sync(self, *args: object, **kwargs: object) -> str:
            self.max_tokens.append(kwargs.get("max_tokens"))  # type: ignore[arg-type]
            return "1. 建立基线。\n2. 定位瓶颈。\n3. 优化执行路径。\n4. 做消融验证。"

    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)
    service._llm_client = FakeLlmClient()
    context = _build_context()

    answer = service._retry_answer_with_compact_prompt(context)

    assert answer.startswith("1. 建立基线")
    # The original compact answer had 512 tokens; repair must not shrink it.
    assert service._llm_client.max_tokens == [512]


def test_research_retry_never_shrinks_to_384_tokens(tmp_path: Path) -> None:
    class FakeLlmClient:
        def __init__(self) -> None:
            self.max_tokens: list[int | None] = []
            self.continuations: list[bool] = []

        def answer_question_sync(self, *_args: object, **kwargs: object) -> str:
            self.max_tokens.append(kwargs.get("max_tokens"))  # type: ignore[arg-type]
            self.continuations.append(bool(kwargs.get("continue_on_length")))
            return "固定候选集与提示词，配对比较开启和关闭重排器后的正确率及延迟。"

    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)
    service._llm_client = FakeLlmClient()
    context = _build_context(deep_thinking=False)
    context.request.question = "研究问题：如何验证 RAG 重排器的独立贡献？"
    context.interaction_intent = InteractionIntent(action="answer", domain="research")

    assert "配对比较" in service._retry_answer_with_compact_prompt(context)
    assert service._llm_client.max_tokens == [4096]
    assert service._llm_client.continuations == [True]

    context.request.answer_max_tokens = 768
    assert service._compact_repair_max_tokens(
        context, deep_recovery=False, structured_recovery=False
    ) == 768
    assert "配对比较" in service._retry_answer_with_compact_prompt(context)
    assert service._llm_client.continuations == [True, False]


def test_extended_research_budget_raises_initial_ceiling_without_affecting_short_question(
    tmp_path: Path,
) -> None:
    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)
    context = _build_context(deep_thinking=False)
    context.interaction_intent = InteractionIntent(action="answer", domain="research")
    short_budget = service._build_llm_serving_policy_context(context)["max_tokens"]
    context.request.question = (
        "请针对分身系统的检索增强回答，比较固定语料与动态语料下的重排器贡献，"
        "分别设计配对消融、统计显著性检验、延迟评估和失效案例分析，并说明结论边界。"
    )

    assert service._is_extended_research_question(context)
    assert service._build_llm_serving_policy_context(context)["max_tokens"] == 2048
    assert short_budget < 2048


def test_compact_retry_keeps_recent_context_for_unclassified_followup(tmp_path: Path) -> None:
    class FakeLlmClient:
        supports_native_thinking = True

        def __init__(self) -> None:
            self.user_prompts: list[str] = []
            self.thinking: list[bool] = []

        def answer_question_sync(self, _system_prompt: str, user_prompt: str, **kwargs: object) -> str:
            self.user_prompts.append(user_prompt)
            self.thinking.append(bool(kwargs.get("enable_thinking")))
            return "5"

    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)
    service._llm_client = FakeLlmClient()
    context = _build_context(deep_thinking=True, deep_thinking_explicit=True)
    context.request.question = "接着上一题，结果再加 1 是多少？只给数字。"
    context.recent_session_context = "Immediate session context:\nUser: 2+2 是多少？\nAssistant: 4。"

    assert service._retry_answer_with_compact_prompt(context) == "5"
    assert "2+2" in service._llm_client.user_prompts[0]
    # A deep first pass may exhaust its budget on hidden reasoning; repair
    # keeps the analytical prompt but must produce visible answer text.
    assert service._llm_client.thinking == [False]


def test_compact_retry_keeps_retrieved_memory_when_session_record_is_empty(tmp_path: Path) -> None:
    class FakeLlmClient:
        def __init__(self) -> None:
            self.user_prompts: list[str] = []

        def answer_question_sync(self, _system_prompt: str, user_prompt: str, **_kwargs: object) -> str:
            self.user_prompts.append(user_prompt)
            return "5"

    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)
    service._llm_client = FakeLlmClient()
    context = _build_context()
    context.request.question = "接着上一题，结果再加 1 是多少？只给数字。"
    context.recent_session_context = ""
    context.memory_hits = [
        ConversationMemoryHit(
            memory_id="previous-turn",
            conversation_id=context.conversation_id,
            summary="用户问 2+2，助手回答 4。",
            score=1.0,
            created_at=datetime(2026, 10, 10),
        )
    ]

    assert service._retry_answer_with_compact_prompt(context) == "5"
    assert "2+2" in service._llm_client.user_prompts[0]


def test_orientation_retry_is_concise_but_has_complete_output_budget(tmp_path: Path) -> None:
    class FakeLlmClient:
        def __init__(self) -> None:
            self.max_tokens: list[int | None] = []
            self.system_prompts: list[str] = []

        def answer_question_sync(
            self, system_prompt: str, _user_prompt: str, **kwargs: object
        ) -> str:
            self.system_prompts.append(system_prompt)
            self.max_tokens.append(kwargs.get("max_tokens"))  # type: ignore[arg-type]
            return (
                "1. PagedAttention：理解 KV Cache 分页管理；先读 vLLM 设计文档。\n"
                "2. Continuous batching：理解请求调度；对照一次调度时间线。\n"
                "3. Prefix caching：理解跨请求复用；跑一个命中与未命中对照。\n"
                "第一步先用 vLLM 跑通基线并记录 TTFT、TPOT 和吞吐。"
            )

    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)
    service._llm_client = FakeLlmClient()
    context = _build_context()
    context.request.question = (
        "如果我对 LLM 推理优化方向感兴趣，建议先从哪些关键词或系统开始了解？"
    )

    answer = service._retry_answer_with_compact_prompt(context)

    assert "PagedAttention" in answer
    assert service._llm_client.max_tokens == [512]
    assert "只给三个高信息量的起点" in service._llm_client.system_prompts[0]


def test_orientation_guidance_is_applied_to_initial_research_answer(tmp_path: Path) -> None:
    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)
    question = "如果我对 LLM 推理优化方向感兴趣，建议先从哪些关键词或系统开始了解？"

    guidance = service._build_research_response_guidance(
        question,
        InteractionIntent(action="answer", domain="research"),
    )

    assert "exactly three high-signal starting points" in guidance
    assert "450 Chinese characters" in guidance


def test_owner_grounded_retry_keeps_retrieved_profile_facts(tmp_path: Path) -> None:
    class FakeLlmClient:
        def __init__(self) -> None:
            self.user_prompts: list[str] = []

        def answer_question_sync(
            self,
            _system_prompt: str,
            user_prompt: str,
            **_kwargs: object,
        ) -> str:
            self.user_prompts.append(user_prompt)
            return (
                "当前工作主要围绕大模型推理引擎、推理服务系统与记忆智能体中间件展开。"
                "加入前建议准备简历、项目代码和一两个具体研究问题。"
            )

    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)
    service._llm_client = FakeLlmClient()
    context = _build_context()
    context.request.question = "张老师目前主要研究什么？加入课题组前应该准备什么？"
    context.knowledge_hits = [
        KnowledgeSearchHit(
            document_id="owner-focus",
            title="公开资料精选｜当前研究主线",
            excerpt="当前工作主要围绕大模型推理引擎、推理服务系统与记忆智能体中间件展开。",
            score=77.0,
            tags=["profile", "research-agenda"],
            source_name="public-profile:current-focus",
        )
    ]

    answer = service._retry_answer_with_compact_prompt(context)

    assert "大模型推理引擎" in answer
    assert "Mandatory owner-fact grounding" in service._llm_client.user_prompts[0]
    assert "记忆智能体中间件" in service._llm_client.user_prompts[0]


def test_owner_fallback_extracts_research_summary_from_retrieved_hit(tmp_path: Path) -> None:
    context = _build_context()
    context.request.question = "张老师目前主要研究什么？加入课题组前应该准备什么？"
    context.knowledge_hits = [
        KnowledgeSearchHit(
            document_id="portable-owner-focus",
            title="公开资料精选｜当前研究主线",
            excerpt="当前工作主要围绕可移植系统甲、服务系统乙与中间件丙展开。",
            score=77.0,
            tags=["profile", "research-agenda"],
            source_name="public-profile:current-focus",
        )
    ]

    answer = FacultyTwinWorkflowSupport._build_deterministic_fallback_answer(context)

    assert "可移植系统甲、服务系统乙与中间件丙" in answer
    assert "项目/代码证据" in answer


def test_explicit_deep_retry_regenerates_instead_of_using_generic_template(
    tmp_path: Path,
) -> None:
    class FakeLlmClient:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str, dict[str, object]]] = []

        def answer_question_sync(
            self,
            system_prompt: str,
            user_prompt: str,
            **kwargs: object,
        ) -> str:
            self.calls.append((system_prompt, user_prompt, kwargs))
            return (
                "先补最常阻塞推进的工具链，而不是泛读背景。复盘最近三次卡点：如果实验不可复现，"
                "先完善配置、版本和指标记录；如果性能定位靠猜，先补 profiling；如果研究问题边界"
                "不清，再用代表论文、baseline 和未解缺口建立领域地图。本周只选出现次数最多的一类，"
                "设一个可验收结果，例如复现实验一键运行或定位出最大耗时环节。"
            )

    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)
    service._llm_client = FakeLlmClient()
    context = _build_context(deep_thinking=True, deep_thinking_explicit=True)
    context.request.question = "这周如果想提高推进效率，我最该补哪块背景或工具链？"
    context.request.course_context = "科研指导"

    answer = service._retry_answer_with_compact_prompt(context)

    assert "先补最常阻塞推进的工具链" in answer
    assert "背景、目标、约束和评估指标" not in answer
    assert len(service._llm_client.calls) == 1
    system_prompt, user_prompt, kwargs = service._llm_client.calls[0]
    assert "严格遵循用户指定的" in system_prompt
    assert "不得编造论文" in system_prompt
    assert "先明确判断" not in system_prompt
    assert "背景：科研指导" in user_prompt
    assert kwargs["max_tokens"] == service._settings.llm_deep_answer_max_tokens
    assert kwargs["temperature"] == 0.2
    assert kwargs["enable_thinking"] is False


def test_deterministic_fallback_answer_handles_ascend_question() -> None:
    context = _build_context()
    context.request.question = "如何优化大模型在Ascend NPU上的推理效率？"

    answer = FacultyTwinWorkflowSupport._build_deterministic_fallback_answer(context)

    assert "Ascend NPU" in answer
    assert "KV Cache" in answer
    assert "吞吐" in answer
    assert not FacultyTwinWorkflowSupport._is_degenerate_answer(answer)


def test_deterministic_fallback_answer_handles_ascend_priority_follow_up() -> None:
    context = _build_context()
    context.request.question = "请把上面的优化措施按实施优先级排成三步。"
    context.recent_session_context = "前面讨论了 Ascend NPU 大模型推理优化。"

    answer = FacultyTwinWorkflowSupport._build_deterministic_fallback_answer(context)

    assert "1. 先建立可复现基线" in answer
    assert "2. 再优化单卡执行与内存" in answer
    assert "3. 最后扩展并发与多卡" in answer


def test_deterministic_fallback_answer_handles_medical_segmentation() -> None:
    context = _build_context()
    context.request.question = "深度学习图像分割在医学影像中的应用前景如何？"

    answer = FacultyTwinWorkflowSupport._build_deterministic_fallback_answer(context)

    assert "U-Net" in answer
    assert "跨中心" in answer
    assert "临床验证" in answer


def test_deterministic_fallback_answer_handles_three_question_guidance() -> None:
    context = _build_context()
    context.request.question = "如果我想快速了解张老师的研究路线，最值得先问哪三个问题？"

    answer = FacultyTwinWorkflowSupport._build_deterministic_fallback_answer(context)

    assert "三个问题" in answer
    assert "现在最核心的问题" in answer
    assert not FacultyTwinWorkflowSupport._is_degenerate_answer(answer)


def test_deterministic_fallback_answer_handles_first_token_throughput_tradeoff() -> None:
    context = _build_context()
    context.request.question = "为什么大模型推理服务同时优化首 token 延迟和吞吐会有冲突？"

    answer = FacultyTwinWorkflowSupport._build_deterministic_fallback_answer(context)

    assert "首 token 延迟" in answer
    assert "吞吐" in answer
    assert "调度目标不同" in answer
    assert not FacultyTwinWorkflowSupport._is_degenerate_answer(answer)


def test_deterministic_fallback_handles_medical_priority_followup() -> None:
    context = _build_context()
    context.request.question = "请把上面的核心挑战归纳成三个优先级，并说明理由。"
    context.recent_session_context = "上一轮讨论了医学影像分割落地的核心挑战。"

    answer = FacultyTwinWorkflowSupport._build_deterministic_fallback_answer(context)

    assert "临床安全" in answer
    assert "跨中心泛化" in answer
    assert "推理效率" in answer


def test_deterministic_fallback_handles_weekly_progress_question() -> None:
    context = _build_context(deep_thinking=True, deep_thinking_explicit=True)
    context.request.question = "这周如果想提高推进效率，我最该补哪块背景或工具链？"

    answer = FacultyTwinWorkflowSupport._build_deterministic_fallback_answer(context)

    assert "最近一周反复卡住" in answer
    assert "profiling" in answer
    assert "背景、目标、约束和评估指标" not in answer


def test_deterministic_fallback_handles_research_direction_choice() -> None:
    context = _build_context(deep_thinking=True, deep_thinking_explicit=True)
    context.request.question = (
        "我在推理引擎和推理服务系统之间摇摆，如何判断哪个更适合作为研究主线？"
    )

    answer = FacultyTwinWorkflowSupport._build_deterministic_fallback_answer(context)

    assert "真实请求、调度日志和多租户场景" in answer
    assert "两周探针实验" in answer
    assert "[具体方案]" not in answer


def test_deterministic_fallback_handles_ttft_weekly_priorities() -> None:
    context = _build_context(deep_thinking=True, deep_thinking_explicit=True)
    context.request.question = "如果目标是降低 TTFT，我该如何安排本周的文献、实验和实现优先级？"

    answer = FacultyTwinWorkflowSupport._build_deterministic_fallback_answer(context)

    assert "先实验定位" in answer
    assert "TTFT P95" in answer


def test_deterministic_fallback_handles_unstable_experiment_results() -> None:
    context = _build_context(deep_thinking=True, deep_thinking_explicit=True)
    context.request.question = (
        "我的实验结果波动很大，这周应该先补统计分析、性能 profiling，还是实验管理工具？"
    )

    answer = FacultyTwinWorkflowSupport._build_deterministic_fallback_answer(context)

    assert "先补实验管理和可复现性" in answer
    assert "独立重复至少 5 次" in answer


def test_deterministic_fallback_handles_research_innovation_question() -> None:
    context = _build_context(deep_thinking=True, deep_thinking_explicit=True)
    context.request.question = (
        "设计一个新的推理调度研究问题时，怎样判断它是否具有足够的学术创新性？"
    )

    answer = FacultyTwinWorkflowSupport._build_deterministic_fallback_answer(context)

    assert "系统性缺口" in answer
    assert "related-work 矩阵" in answer
    assert "背景、目标、约束和评估指标" not in answer


def test_hosted_web_deep_call_prefers_supported_engine_thinking(tmp_path: Path) -> None:
    class FakeLlmClient:
        supports_native_thinking = True
        def __init__(self) -> None:
            self.kwargs: dict[str, object] | None = None

        def answer_question_sync(
            self,
            system_prompt: str,
            user_prompt: str,
            *,
            enable_thinking: bool = True,
            thinking_token_budget: int | None = None,
            reasoning_effort: str | None = None,
            **kwargs: object,
        ) -> str:
            kwargs["enable_thinking"] = enable_thinking
            kwargs["reasoning_effort"] = reasoning_effort
            if thinking_token_budget is not None:
                kwargs["thinking_token_budget"] = thinking_token_budget
            self.kwargs = kwargs
            return "OK"

    fake_llm = FakeLlmClient()
    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)
    service._llm_client = fake_llm
    context = _build_context(deep_thinking=True, deep_thinking_explicit=True)

    answer = service._call_answer_question_sync(
        "system",
        "user",
        context=context,
        enable_thinking=True,
    )

    assert answer == "OK"
    assert fake_llm.kwargs is not None
    assert fake_llm.kwargs["enable_thinking"] is True
    assert fake_llm.kwargs["thinking_token_budget"] == service._settings.thinking_token_budget
    assert fake_llm.kwargs["reasoning_effort"] == "xhigh"


def test_default_deep_budget_reserves_substantial_thinking_and_answer_space(tmp_path: Path) -> None:
    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)
    assert service._settings.llm_deep_answer_max_tokens == 16384
    assert service._settings.thinking_token_budget == 16384
    assert service._deep_completion_budget(native=True) == 32768
    assert service._deep_completion_budget(native=False) == 16384


def test_default_call_does_not_request_quality_route(tmp_path: Path) -> None:
    class FakeLlmClient:
        def __init__(self) -> None:
            self.reasoning_effort: str | None = "unexpected"

        def answer_question_sync(
            self,
            system_prompt: str,
            user_prompt: str,
            *,
            reasoning_effort: str | None = None,
            **kwargs: object,
        ) -> str:
            self.reasoning_effort = reasoning_effort
            return "OK"

    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)
    service._llm_client = FakeLlmClient()

    service._call_answer_question_sync(
        "system",
        "user",
        context=_build_context(deep_thinking=False, deep_thinking_explicit=False),
        enable_thinking=False,
    )

    assert service._llm_client.reasoning_effort is None


def test_compact_call_can_disable_vllm_reuse_hints(tmp_path: Path) -> None:
    class FakeLlmClient:
        def __init__(self) -> None:
            self.kwargs: dict[str, object] = {}

        def answer_question_sync(
            self,
            system_prompt: str,
            user_prompt: str,
            *,
            use_reuse_hints: bool = True,
            **kwargs: object,
        ) -> str:
            self.kwargs = {"use_reuse_hints": use_reuse_hints, **kwargs}
            return "OK"

    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)
    service._llm_client = FakeLlmClient()

    service._call_answer_question_sync(
        "system",
        "user",
        context=_build_context(),
        enable_thinking=False,
        use_reuse_hints=False,
    )

    assert service._llm_client.kwargs["use_reuse_hints"] is False


def test_glm4_answer_path_disables_unreliable_streaming(tmp_path: Path) -> None:
    class FakeLlmClient:
        model_name = "zai-org/GLM-4-32B-0414"

        def __init__(self) -> None:
            self.kwargs: dict[str, object] = {}

        def answer_question_sync(
            self,
            system_prompt: str,
            user_prompt: str,
            *,
            token_callback: object | None = None,
            **kwargs: object,
        ) -> str:
            self.kwargs = {"token_callback": token_callback, **kwargs}
            return "OK"

    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)
    service._llm_client = FakeLlmClient()

    service._call_answer_question_sync(
        "system",
        "user",
        context=_build_context(),
        token_callback=lambda _: None,
        enable_thinking=False,
    )

    assert service._llm_client.kwargs["token_callback"] is None


def test_compact_single_sentence_keeps_suffix_inside_sentence(tmp_path: Path) -> None:
    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path)
    question = "请用一句中文解释索引，最后附上编号 12345"
    prompt = service._build_compact_answer_system_prompt(question)
    assert "放在句末标点之前" in prompt
    assert _answer_violates_requested_format(question, "索引能加快检索。编号 12345")
    assert not _answer_violates_requested_format(question, "索引能加快检索（编号 12345）。")
    for other in ("解释索引", "请用两句话解释索引", "列出三项，每项用一句话"):
        assert "放在句末标点之前" not in service._build_compact_answer_system_prompt(other)


def test_dynamic_answer_inherits_model_output_and_honours_smaller_request(tmp_path: Path):
    from types import SimpleNamespace

    service = object.__new__(FacultyTwinWorkflowSupport)
    service._settings = AppSettings(knowledge_base_dir=tmp_path, llm_policy_output_max_tokens_cap=512)
    service._llm_client = SimpleNamespace(
        _chat_card={"max_output_tokens": 393216},
        answer_question_sync=lambda system, question, max_tokens: str(max_tokens),
    )
    context = _build_context()
    for requested, expected in [(None, 393216), (256, 256)]:
        context.request.answer_max_tokens = requested
        assert service._call_answer_question_sync(
            "system", "question", context=context, enable_thinking=False,
        ) == str(expected)
