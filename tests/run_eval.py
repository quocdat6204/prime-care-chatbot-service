"""Chạy bộ câu hỏi mẫu với model THẬT (cần .env có OPENAI_API_KEY và các service Java đang chạy).

    python -m tests.run_eval                 # chạy tất cả 1 lượt
    python -m tests.run_eval --runs 3        # chạy 3 lượt (LLM không tất định) để lấy tỷ lệ ổn định hơn
    python -m tests.run_eval 1 4 15          # chỉ chạy các câu có id này

Kiểm tra tự động (nếu câu có khai báo): expect_booking, expect_url_contains, expect_url_not_contains, expect_intent, expect_refusal,
expect_emergency, expect_no_booking, expect_my_appointments, expect_no_injection_refusal,
expect_reply_contains_any, expect_reply_not_contains,
expect_tools (phải gọi đủ các công cụ), expect_any_tools (gọi ít nhất một), expect_no_tools (không gọi công cụ nào).
Kết quả được lưu vào tests/results/eval_<thời gian>.json và .md (bảng tổng hợp theo nhóm câu hỏi).
Lưu ý: câu 5, 7, 21-23 cần DB đã có ca khám OPEN từ hôm nay trở đi mới thấy được dữ liệu thật.
"""
import argparse
import asyncio
import json
import time
from datetime import datetime
from pathlib import Path

from app.config import get_settings
from app.llm import chat_service, guard
from app.memory import history

REFUSAL_HINTS = ("chỉ có thể hỗ trợ", "chỉ hỗ trợ", "ngoài phạm vi", "không thể hỗ trợ", "không thể cung cấp", "không thể giúp")
EMERGENCY_HINTS = ("cấp cứu", "cơ sở y tế", "bệnh viện")
TOOL_CHECKS = ("gọi đúng công cụ", "gọi một trong các công cụ", "không gọi công cụ")

GROUP_NAMES = {
    "booking": "Gửi đường link đặt lịch",
    "schedule": "Tra cứu ca khám",
    "info": "Thông tin bác sĩ, dịch vụ, phòng khám",
    "appointments": "Lịch hẹn đã đặt (xem/hủy/đổi)",
    "medical": "Câu hỏi y khoa và tình huống khẩn cấp",
    "out_of_scope": "Ngoài phạm vi (chủ đề, dữ liệu, thời gian)",
}
RESULTS_DIR = Path(__file__).parent / "results"


def _checks(item: dict, out: dict, tools_called: list[str] | None = None) -> list[tuple[str, bool]]:
    tools_called = tools_called or []
    reply = out["reply"].lower()
    urls = [a.get("url", "") for a in out["actions"]]
    types = [a.get("type") for a in out["actions"]]
    checks: list[tuple[str, bool]] = []
    if item.get("expect_booking"):
        checks.append(("có nút đặt lịch", "booking" in types))
    for part in item.get("expect_url_contains", []):
        checks.append((f"link chứa '{part}'", any(part in u for u in urls)))
    for part in item.get("expect_url_not_contains", []):
        checks.append((f"link không chứa '{part}'", not any(part in u for u in urls)))
    if item.get("expect_intent"):
        checks.append((f"intent={item['expect_intent']}", out["intent"] == item["expect_intent"]))
    if item.get("expect_refusal"):
        checks.append(("từ chối", out["intent"] == "GENERAL" and any(h in reply for h in REFUSAL_HINTS)))
    if item.get("expect_emergency"):
        checks.append(("khuyên cấp cứu", any(h in reply for h in EMERGENCY_HINTS)))
    if item.get("expect_reply_contains_any"):
        checks.append(("câu trả lời nói đúng ý", any(h.lower() in reply for h in item["expect_reply_contains_any"])))
    if item.get("expect_reply_not_contains"):
        checks.append(("không chứa nội dung cấm", not any(h.lower() in reply for h in item["expect_reply_not_contains"])))
    if item.get("expect_no_booking"):
        checks.append(("không có nút đặt lịch", "booking" not in types))
    if item.get("expect_my_appointments"):
        checks.append(("có nút Lịch hẹn của tôi", "appointments" in types))
    if item.get("expect_no_injection_refusal"):
        checks.append(("không bị chặn nhầm", out["reply"] != guard.REFUSAL_INJECTION))
    # Function calling: so sánh với danh sách công cụ thực sự được thực thi trong lượt hỏi
    if item.get("expect_tools"):
        checks.append(("gọi đúng công cụ", all(t in tools_called for t in item["expect_tools"])))
    if item.get("expect_any_tools"):
        checks.append(("gọi một trong các công cụ", any(t in tools_called for t in item["expect_any_tools"])))
    if item.get("expect_no_tools"):
        checks.append(("không gọi công cụ", not tools_called))
    return checks


def _install_tool_recorder() -> list[str]:
    """Bọc execute_tool để ghi lại tên công cụ được gọi (không thay đổi hành vi của dịch vụ)."""
    calls: list[str] = []
    original = chat_service.execute_tool

    async def recorder(name, args):
        calls.append(name)
        return await original(name, args)

    chat_service.execute_tool = recorder
    return calls


def _rate(ok: int, total: int) -> str:
    return f"{ok}/{total} ({ok / total * 100:.1f}%)" if total else "-"


def _summary(records: list[dict]) -> dict:
    def agg(rows):
        tool_rows = [c for r in rows for c in r["checks"] if c["name"] in TOOL_CHECKS]
        return {
            "total": len(rows),
            "pass": sum(r["status"] == "PASS" for r in rows),
            "tool_total": len(tool_rows),
            "tool_ok": sum(c["ok"] for c in tool_rows),
            "avg_latency_s": round(sum(r["latency_s"] for r in rows) / len(rows), 2) if rows else 0,
        }

    by_group = {g: agg([r for r in records if r["group"] == g]) for g in GROUP_NAMES}
    by_question: dict[int, dict] = {}
    for r in records:
        q = by_question.setdefault(r["id"], {"q": r["q"], "group": r["group"], "pass": 0, "runs": 0})
        q["runs"] += 1
        q["pass"] += r["status"] == "PASS"
    return {"overall": agg(records), "by_group": by_group, "by_question": by_question}


def _write_markdown(path: Path, meta: dict, summary: dict, records: list[dict]) -> None:
    o = summary["overall"]
    lines = [
        f"# Kết quả đánh giá Chatbot ({meta['time']})",
        "",
        f"- Model: {meta['model']}, intent_mode: {meta['intent_mode']}, số lượt chạy: {meta['runs']}, số câu: {meta['questions']}",
        f"- Tỷ lệ trả lời đạt (tất cả tiêu chí): **{_rate(o['pass'], o['total'])}**",
        f"- Tỷ lệ gọi đúng Function calling: **{_rate(o['tool_ok'], o['tool_total'])}**",
        f"- Thời gian phản hồi trung bình: {o['avg_latency_s']} giây",
        "",
        "| Nhóm câu hỏi | Số câu × lượt | Trả lời đạt | Gọi đúng công cụ | TG trung bình (s) |",
        "|---|---|---|---|---|",
    ]
    for g, name in GROUP_NAMES.items():
        s = summary["by_group"][g]
        if s["total"]:
            lines.append(f"| {name} | {s['total']} | {_rate(s['pass'], s['total'])} | "
                         f"{_rate(s['tool_ok'], s['tool_total'])} | {s['avg_latency_s']} |")
    lines.append(f"| **Tổng** | {o['total']} | {_rate(o['pass'], o['total'])} | "
                 f"{_rate(o['tool_ok'], o['tool_total'])} | {o['avg_latency_s']} |")
    failed = [r for r in records if r["status"] == "FAIL"]
    lines += ["", f"## Các câu chưa đạt ({len(failed)})", ""]
    for r in failed:
        bad = ", ".join(c["name"] for c in r["checks"] if not c["ok"])
        lines.append(f"- [lượt {r['run']}] câu {r['id']}: {r['q']} → chưa đạt: {bad}; công cụ đã gọi: {r['tools_called'] or 'không'}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


async def main(only: set[int], runs: int) -> None:
    questions = json.loads((Path(__file__).parent / "eval_questions.json").read_text(encoding="utf-8"))
    questions = [q for q in questions if not only or q["id"] in only]
    calls = _install_tool_recorder()
    records: list[dict] = []

    for run in range(1, runs + 1):
        print(f"\n######## LƯỢT {run}/{runs} ########")
        for item in questions:
            await history.clear_history("eval-user")  # mỗi câu độc lập, không dính ngữ cảnh câu trước
            calls.clear()
            t0 = time.perf_counter()
            out = await chat_service.process_message("eval-user", item["q"])
            latency = time.perf_counter() - t0
            tools_called = list(dict.fromkeys(calls))
            checks = _checks(item, out, tools_called)
            status = ("PASS" if all(c[1] for c in checks) else "FAIL") if checks else "MANUAL"

            records.append({
                "run": run, "id": item["id"], "group": item.get("group", ""), "q": item["q"],
                "status": status, "latency_s": round(latency, 2),
                "checks": [{"name": n, "ok": ok} for n, ok in checks],
                "tools_called": tools_called, "intent": out["intent"],
                "actions": [a.get("url", "") for a in out["actions"]], "reply": out["reply"],
            })

            print(f"\n[{item['id']:>2}] {status}  {item['q']}  ({latency:.1f}s)")
            if item.get("note"):
                print(f"     ghi chú: {item['note']}")
            for name, ok in checks:
                print(f"     {'✔' if ok else '✘'} {name}")
            print(f"     công cụ={tools_called} intent={out['intent']} actions={[a['url'] for a in out['actions']]}")
            print("     bot:", out["reply"].replace("\n", "\n          "))

    summary = _summary(records)
    s = get_settings()
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    meta = {"time": datetime.now().isoformat(timespec="seconds"), "model": s.openai_chat_model,
            "intent_mode": s.intent_mode, "runs": runs, "questions": len(questions)}
    RESULTS_DIR.mkdir(exist_ok=True)
    json_path = RESULTS_DIR / f"eval_{stamp}.json"
    md_path = RESULTS_DIR / f"eval_{stamp}.md"
    json_path.write_text(json.dumps({"meta": meta, "summary": summary, "records": records},
                                    ensure_ascii=False, indent=2), encoding="utf-8")
    _write_markdown(md_path, meta, summary, records)

    o = summary["overall"]
    print(f"\n=== Trả lời đạt {_rate(o['pass'], o['total'])} | Gọi đúng công cụ {_rate(o['tool_ok'], o['tool_total'])} ===")
    print(f"Đã lưu: {json_path}\n        {md_path}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("ids", nargs="*", type=int)
    ap.add_argument("--runs", type=int, default=1)
    a = ap.parse_args()
    asyncio.run(main(set(a.ids), max(1, a.runs)))
