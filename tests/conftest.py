"""Mặc định test chạy chế độ 'rules' (xác định, không phụ thuộc model). Test của chế độ 'model' tự bật bằng fixture model_mode."""
import os

os.environ["INTENT_MODE"] = "rules"  # đặt trước khi Settings được tạo; biến môi trường thắng file .env

import pytest  # noqa: E402

from app.config import get_settings  # noqa: E402


@pytest.fixture(autouse=True)
def frozen_today(monkeypatch):
    """Các test dùng ngày cố định quanh 2026-11-11 (Thứ Tư); khoảng đặt lịch 5 ngày là 11 -> 15/11."""
    from datetime import date

    from app.llm import tools

    monkeypatch.setattr(tools, "today", lambda: date(2026, 11, 11))


@pytest.fixture
def model_mode(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "intent_mode", "model")
    return s


@pytest.fixture(autouse=True)
def default_sessions(request, monkeypatch):
    """Không gọi clinic-service thật trong unit test: mặc định ngày nào cũng có 1 ca còn chỗ
    (test cần dữ liệu khác thì tự monkeypatch lại)."""
    async def one_free(date, doctor_id=None):
        return [{"doctor_id": doctor_id or 3, "date": date, "available_slots": 2}]

    if "get_sessions" not in request.node.name:  # test của chính hàm get_sessions thì giữ hàm thật
        monkeypatch.setattr("app.clients.clinic.get_sessions", one_free)
