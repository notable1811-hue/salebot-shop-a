"""Vòng lặp tool use với Claude (Messages API, tự quản vòng lặp để chặn việc GHI ở chế độ shadow)."""
import logging
from dataclasses import dataclass, field

import anthropic

from app import config
from app.agent import output_filter
from app.agent.tools import TOOLS, ToolContext, ToolError, dumps, run_tool

log = logging.getLogger(__name__)
MAX_STEPS = 8

_client: anthropic.AsyncAnthropic | None = None


def client() -> anthropic.AsyncAnthropic:
    global _client
    if _client is None:
        _client = anthropic.AsyncAnthropic(api_key=config.ANTHROPIC_API_KEY or None, max_retries=2)
    return _client


# worker.init gắn hàm ghi chi phí vào DB: cost_sink(kind, usd)
cost_sink = None


def record_extra(kind: str, model: str, usage) -> None:
    """Ghi chi phí 1 lần gọi AI ngoài lượt trả lời khách (dịch, khai báo sản phẩm) để báo cáo đủ."""
    if usage is None or cost_sink is None:
        return
    p_in, p_out, p_cr, p_cw = next((v for k, v in config.MODEL_PRICES.items() if (model or "").startswith(k)),
                                   config.MODEL_PRICES["claude-opus-5-5"])
    usd = ((getattr(usage, "input_tokens", 0) or 0) * p_in + (getattr(usage, "output_tokens", 0) or 0) * p_out
           + (getattr(usage, "cache_read_input_tokens", 0) or 0) * p_cr
           + (getattr(usage, "cache_creation_input_tokens", 0) or 0) * p_cw) / 1_000_000
    try:
        cost_sink(kind, usd)
    except Exception:
        log.exception("Không ghi được chi phí %s", kind)


async def translate_vi(text: str) -> str:
    """Dịch câu (Thái/Anh) sang tiếng Việt cho sale đọc. Lỗi → trả chuỗi rỗng (không chặn việc báo)."""
    if not text.strip():
        return ""
    try:
        resp = await client().messages.create(
            model=config.BOT_MODEL, max_tokens=600,
            system="Dịch đoạn sau sang tiếng Việt tự nhiên, ngắn gọn. Chỉ trả về bản dịch, không giải thích.",
            messages=[{"role": "user", "content": text}])
        record_extra("dich", resp.model, resp.usage)
        return " ".join("".join(b.text for b in resp.content if b.type == "text").split())
    except Exception:
        log.exception("Dịch sang tiếng Việt lỗi")
        return ""


@dataclass
class AgentResult:
    messages: list[str]
    no_reply: bool
    usage: dict = field(default_factory=dict)
    cost_usd: float = 0.0
    tool_calls: list[dict] = field(default_factory=list)
    error: str | None = None


def cost_of(u: dict) -> float:
    return (u.get("input", 0) * config.PRICE_IN + u.get("output", 0) * config.PRICE_OUT
            + u.get("cache_read", 0) * config.PRICE_CACHE_READ
            + u.get("cache_write", 0) * config.PRICE_CACHE_WRITE) / 1_000_000


def split_reply(text: str) -> list[str]:
    text = text.replace("**", "").replace("__", "")  # Messenger không hiển thị Markdown
    parts = [p.strip() for p in text.replace("\r", "").split("\n---\n")]
    return [p for p in parts if p][:3]


REWRITE = ("Your last output is not a message for the customer: it contains notes about yourself, the tools or the "
           "reply, or it is not (fully) in Thai. Write ONLY the final Thai message the customer will read (no notes, no "
           "English, no explanation, no quotes), or exactly [NO_REPLY] if no reply is needed.")
NUDGE = ("You ended the turn without a message for the customer, but the customer is waiting for an answer. Only your "
         "final text reaches the customer: text written next to a tool call was NOT sent, and photos alone are not an "
         "answer. Write now ONLY the message for the customer (Thai, or English if the customer writes only "
         "English), answering their latest message(s) and following "
         "all the rules. Output exactly [NO_REPLY] only if the latest message really needs no answer.")


def _text_of(resp) -> str:
    return "\n".join(b.text for b in resp.content if b.type == "text").strip()


async def run_agent(system: str, user_content: list[dict], ctx: ToolContext,
                    only_tools: set[str] | None = None, allow_english: bool = False) -> AgentResult:
    """only_tools: chỉ cho AI dùng các tool này (vd trả lời bình luận: chỉ tool đọc + chuyển sale).
    allow_english: khách nhắn toàn tiếng Anh → không lọc câu tiếng Anh.
    ctx.must_reply: tin khách cần trả lời → AI kết thúc mà không có câu nào thì bắt viết lại 1 lần (không gọi tool)."""
    messages = [{"role": "user", "content": user_content}]
    usage = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
    calls: list[dict] = []
    tools = [dict(t) for t in TOOLS if not only_tools or t["name"] in only_tools]
    tools[-1] = {**tools[-1], "cache_control": {"type": "ephemeral"}}  # cache tools + system
    resp = None
    early_text = ""  # chữ AI viết cùng lúc gọi tool (không gửi cho khách), chỉ để ghi log
    checked = False
    for step in range(MAX_STEPS):
        resp = await client().messages.create(
            model=config.BOT_MODEL,
            max_tokens=4096,
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            tools=tools,
            messages=messages,
            output_config={"effort": config.BOT_EFFORT},
        )
        u = resp.usage
        usage["input"] += u.input_tokens or 0
        usage["output"] += u.output_tokens or 0
        usage["cache_read"] += getattr(u, "cache_read_input_tokens", 0) or 0
        usage["cache_write"] += getattr(u, "cache_creation_input_tokens", 0) or 0
        if resp.stop_reason != "tool_use":
            problem = None
            if ctx.final_check and not checked and resp.stop_reason == "end_turn" and step < MAX_STEPS - 3:
                problem = ctx.final_check(_text_of(resp), calls)
            if not problem:
                break
            checked = True
            log.warning("Câu trả lời phạm quy tắc, cho AI soạn lại: %s", problem[:80])
            if _text_of(resp):
                messages.append({"role": "assistant", "content": resp.content})
            messages.append({"role": "user", "content": problem})
            continue
        early_text = (early_text + "\n" + _text_of(resp)).strip()
        messages.append({"role": "assistant", "content": resp.content})
        results = []
        for block in resp.content:
            if block.type != "tool_use":
                continue
            try:
                out = await run_tool(ctx, block.name, dict(block.input))
                is_error = False
            except ToolError as e:
                out, is_error = {"error": str(e)}, True
            except Exception as e:  # lỗi POS/mạng: báo cho AI, không làm sập
                log.exception("tool %s lỗi", block.name)
                out, is_error = {"error": f"internal_error:{type(e).__name__}"}, True
            calls.append({"tool": block.name, "input": dict(block.input), "output": out})
            results.append({"type": "tool_result", "tool_use_id": block.id, "content": dumps(out),
                            **({"is_error": True} if is_error else {})})
        messages.append({"role": "user", "content": results})
    else:
        return AgentResult([], True, usage, cost_of(usage), calls, error="too_many_steps")

    if resp.stop_reason == "refusal":
        return AgentResult([], True, usage, cost_of(usage), calls, error="refusal")

    async def ask_again(instruction: str) -> str:
        if _text_of(resp):  # câu trả lời rỗng thì không được đưa lại vào hội thoại
            messages.append({"role": "assistant", "content": resp.content})
        messages.append({"role": "user", "content": instruction})
        try:
            r = await client().messages.create(
                model=config.BOT_MODEL, max_tokens=2048,
                system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                tools=tools, tool_choice={"type": "none"}, messages=messages,
                output_config={"effort": config.BOT_EFFORT})
            u = r.usage
            usage["input"] += u.input_tokens or 0
            usage["output"] += u.output_tokens or 0
            usage["cache_read"] += getattr(u, "cache_read_input_tokens", 0) or 0
            usage["cache_write"] += getattr(u, "cache_creation_input_tokens", 0) or 0
            return _text_of(r)
        except Exception:
            log.exception("Cho AI viết lại lỗi")
            return ""

    text = _text_of(resp)
    rewritten = False
    if text in ("", "[NO_REPLY]") and ctx.must_reply and not ctx.handed_off:
        log.warning("AI im lặng với tin cần trả lời (stop=%s, text=%r, chữ kèm tool=%r), cho viết lại",
                    resp.stop_reason, text, early_text[:300])
        text, rewritten = await ask_again(NUDGE), True
    if text in ("", "[NO_REPLY]"):
        return AgentResult([], True, usage, cost_of(usage), calls)
    cleaned = output_filter.clean(text, allow_english)
    if not allow_english and (not output_filter.has_thai(cleaned) or output_filter.english_sentence(cleaned)):
        # Ghi chú nội bộ / câu tiếng Anh, không có câu tiếng Thái cho khách → bảo AI viết lại 1 lần (không gọi tool)
        log.warning("AI trả câu không phải tiếng Thái, cho viết lại: %r", text[:200])
        text = "" if rewritten else await ask_again(REWRITE)
        if text == "[NO_REPLY]":
            return AgentResult([], True, usage, cost_of(usage), calls)
        cleaned = output_filter.clean(text)
        if not output_filter.has_thai(cleaned) or output_filter.english_sentence(cleaned):
            return AgentResult([], True, usage, cost_of(usage), calls, error="no_thai_reply")
    if not cleaned.strip():
        return AgentResult([], True, usage, cost_of(usage), calls)
    return AgentResult(split_reply(cleaned), False, usage, cost_of(usage), calls)
