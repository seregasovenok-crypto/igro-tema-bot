"""Разведка: какие зеркала Common Voice (CC0) с русским языком доступны без токена."""
from huggingface_hub import HfApi
api = HfApi()
for q in ("common_voice", "common-voice", "commonvoice"):
    for d in api.list_datasets(search=q, limit=200, full=True):
        g = getattr(d, "gated", None)
        if g:
            continue
        tags = " ".join(d.tags or [])
        if "ru" in tags or "russian" in d.id.lower() or "_ru" in d.id.lower() or "-ru" in d.id.lower():
            print(d.id, "| downloads", d.downloads, "|", tags[:200])
