import re
import unicodedata
from typing import Any

from app.clients.common import cached_fetch
from app.config import get_settings

RANK_TITLES = {
    "PROFESSOR": "Giáo sư",
    "DOCTORATE": "Tiến sĩ",
    "MASTER": "Thạc sĩ",
}


_TITLE_PREFIX_RE = re.compile(r"^(GS|PGS|TS|ThS|BS|CKI{1,2}|BSCK\w*)\b", re.IGNORECASE)


def normalize(text: str) -> str:
    """Bỏ dấu tiếng Việt, hạ chữ thường, gộp khoảng trắng - để so tên không phân biệt dấu."""
    text = text.replace("đ", "d").replace("Đ", "D")
    text = unicodedata.normalize("NFD", text)
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", text).strip().lower()


async def list_doctors() -> list[dict[str, Any]]:
    """Chỉ giữ id, tên, học hàm. KHÔNG lấy ava (có thể là base64 rất lớn), email, sđt."""
    s = get_settings()
    raw = await cached_fetch(
        "chat:cache:doctors", s.doctors_cache_seconds, f"{s.user_service_url}/users/doctors"
    )
    doctors = []
    for d in raw or []:
        name = d.get("fullName")
        # Tên trong DB thường đã có học hàm ("GS. TS. ...") -> không thêm lần nữa
        has_title = bool(name and _TITLE_PREFIX_RE.match(name.strip()))
        doctors.append(
            {
                "id": d.get("id"),
                "name": name,
                "title": None if has_title else RANK_TITLES.get(d.get("rank") or "", None),
            }
        )
    return doctors


_NAME_STOPWORDS = {"van", "thi", "ths", "pgs"}
# Học hàm/học vị và cách gọi đứng trước tên ("GS. TS.", "ThS. BS.", "bác sĩ", "dr") - bỏ khi so tên
_TITLE_WORDS = {"gs", "pgs", "ts", "ths", "bs", "bsck", "bscki", "bsckii", "cki", "ckii", "dr"}


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", normalize(text or ""))


def _strip_titles(tokens: list[str]) -> list[str]:
    """Bỏ các từ học hàm / 'bác sĩ' ở ĐẦU chuỗi (không bỏ ở giữa vì có thể là tên thật, vd 'Bắc')."""
    while tokens:
        if tokens[:2] == ["bac", "si"]:
            tokens = tokens[2:]
        elif tokens[0] in _TITLE_WORDS:
            tokens = tokens[1:]
        else:
            break
    return tokens


def name_tokens(name: str | None) -> list[str]:
    """'ThS. BS. Lê Quang C' -> ['le', 'quang', 'c']."""
    return _strip_titles(_words(name or ""))


async def match_doctor_in_text(text: str) -> int | None:
    """Tìm bác sĩ được nhắc trong câu (chỉ khi câu có 'bác sĩ/bs/dr').
    Ưu tiên gọi theo tên cuối: ngay sau 'bác sĩ' là một hoặc vài từ cuối của tên
    ('bác sĩ C', 'bác sĩ Quang C', 'bác sĩ Lê Quang C'). Không có thì xét từ dài >= 3 ký tự trong tên ('bác sĩ Quang').
    Chỉ trả id khi khớp ĐÚNG MỘT bác sĩ, nhập nhằng thì trả None để không chọn nhầm người."""
    words = _words(text)
    starts = []
    for i, w in enumerate(words):
        if words[i:i + 2] == ["bac", "si"]:
            starts.append(i + 2)
        elif w in ("bs", "dr"):
            starts.append(i + 1)
    if not starts:
        return None
    doctors = await list_doctors()

    # 1) Tên cuối: words sau 'bác sĩ' (đã bỏ học hàm) bắt đầu bằng k từ cuối của tên, lấy k dài nhất
    best: dict[Any, int] = {}
    for st in starts:
        after = _strip_titles(words[st:])
        for d in doctors:
            nt = name_tokens(d["name"])
            for k in range(len(nt), 0, -1):
                if after[:k] == nt[-k:]:
                    best[d["id"]] = max(best.get(d["id"], 0), k)
                    break
    if best:
        top = max(best.values())
        ids = [i for i, k in best.items() if k == top]
        return ids[0] if len(ids) == 1 else None

    # 2) Dự phòng: một từ đủ dài trong tên xuất hiện trong câu ('bác sĩ Quang')
    word_set = set(words)
    hits = []
    for d in doctors:
        tokens = [t for t in name_tokens(d["name"]) if len(t) >= 3 and t not in _NAME_STOPWORDS]
        if any(t in word_set for t in tokens):
            hits.append(d["id"])
    return hits[0] if len(hits) == 1 else None


async def find_doctors(name: str | None = None) -> list[dict[str, Any]]:
    """Tìm theo tên, không phân biệt dấu, so theo TỪ nguyên vẹn (không so chữ cái nằm trong từ khác).
    Ưu tiên khớp phần cuối của tên ('C', 'Quang C', 'Lê Quang C' -> Lê Quang C);
    không có thì lấy bác sĩ có đủ các từ đã nhập ('Quang', 'Hoàng Nam')."""
    doctors = await list_doctors()
    if not name or not name.strip():
        return doctors
    q = _strip_titles(_words(name))
    if not q:
        return doctors
    named = [(d, name_tokens(d["name"])) for d in doctors if d["name"]]
    suffix = [d for d, nt in named if nt[-len(q):] == q]
    if suffix:
        return suffix
    return [d for d, nt in named if all(t in nt for t in q)]
