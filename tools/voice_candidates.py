"""Подбор голоса: ищем низкие мужские голоса в аудиокнигах LibriVox (общественное достояние),
вырезаем образец 10–18 с и озвучиваем им тестовый текст через CosyVoice 3.
Запускается из корня клона CosyVoice. Результат: OUT/NN_*.mp3 + README.md.
"""
import json
import os
import subprocess
import sys
import time
import urllib.parse
import urllib.request

import numpy as np

sys.path.insert(0, os.getcwd())
sys.path.append(os.path.join(os.getcwd(), "third_party/Matcha-TTS"))
OUT = os.environ.get("OUT", "/tmp/vc_out")
WORK = "/tmp/vc_work"
os.makedirs(OUT, exist_ok=True)
os.makedirs(WORK, exist_ok=True)
N_PICK = int(os.environ.get("N_PICK", "4"))
UA = {"User-Agent": "Mozilla/5.0 (voice-candidates)"}

TEXT = ("Халява и горячие скидки дня! Hunt: Showdown тысяча восемьсот девяносто шесть в Steam со скидкой "
        "шестьдесят пять процентов, сейчас всего пятьсот шестьдесят шесть рублей. "
        "А Warhammer сорок тысяч: Dawn of War четыре уже вышла в ранний доступ. "
        "Подписывайся, чтобы не пропустить халяву!")


def get_json(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def search():
    q = "collection:librivoxaudio AND (language:Russian OR language:rus)"
    url = ("https://archive.org/advancedsearch.php?" + urllib.parse.urlencode(
        {"q": q, "fl[]": ["identifier", "title"], "rows": 120, "output": "json"}, doseq=True))
    return get_json(url)["response"]["docs"]


def pitch_stats(wav):
    import soundfile as sf
    x, sr = sf.read(wav)
    if x.ndim > 1:
        x = x.mean(1)
    fl, hop = int(sr * 0.04), int(sr * 0.02)
    f0, en = [], []
    for s in range(0, len(x) - fl, hop):
        fr = x[s:s + fl]
        e = float(np.sqrt((fr ** 2).mean()))
        en.append(e)
        if e < 0.02:
            continue
        fr = fr - fr.mean()
        ac = np.correlate(fr, fr, "full")[fl - 1:]
        lo, hi = int(sr / 400), int(sr / 70)
        k = lo + int(np.argmax(ac[lo:hi]))
        if ac[k] > 0.5 * ac[0]:
            f0.append(sr / k)
    if len(f0) < 50:
        return None
    f0 = np.array(f0)
    return {"median": float(np.median(f0)), "spread": float(np.percentile(f0, 90) / np.percentile(f0, 10)),
            "voiced": float((np.array(en) > 0.02).mean())}


def clip(url, start, dur, dst):
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(start), "-t", str(dur), "-i", url,
                        "-ac", "1", "-ar", "16000", dst], capture_output=True, timeout=180)
    return r.returncode == 0 and os.path.exists(dst) and os.path.getsize(dst) > 100000


def candidates():
    found = []
    for doc in search():
        ident = doc["identifier"]
        try:
            meta = get_json(f"https://archive.org/metadata/{ident}")
        except Exception as e:  # noqa: BLE001
            print("meta", ident, e)
            continue
        mp3s = sorted(f["name"] for f in meta.get("files", []) if f["name"].endswith("_64kb.mp3"))
        if not mp3s:
            continue
        for name in mp3s[1:3] or mp3s[:1]:  # первая глава часто с длинным вступлением, берём 2-ю и 3-ю
            url = f"https://archive.org/download/{ident}/{urllib.parse.quote(name)}"
            wav = os.path.join(WORK, f"{ident}_{len(found)}.wav")
            if not clip(url, 75, 30, wav):
                continue
            st = pitch_stats(wav)
            print(ident, name, st)
            if st and 88 <= st["median"] <= 145 and st["voiced"] > 0.6:
                found.append({"ident": ident, "title": doc.get("title"), "file": name, "url": url,
                              "wav": wav, **st})
            time.sleep(0.5)
        if len(found) >= 30:
            break
    return found


def prompt_from(cand, asr):
    """Режем образец по границам фраз, которые нашёл Whisper, и берём их текст как подсказку."""
    res = asr.transcribe(cand["wav"], language="ru")
    segs = [s for s in res["segments"] if s["end"] - s["start"] > 1.0]
    best = None
    for i in range(len(segs)):
        for j in range(i, len(segs)):
            dur = segs[j]["end"] - segs[i]["start"]
            if 9 <= dur <= 18:
                best = (segs[i]["start"], segs[j]["end"], " ".join(s["text"].strip() for s in segs[i:j + 1]))
                break
        if best:
            break
    if not best:
        return None
    a, b, text = best
    dst = cand["wav"].replace(".wav", "_prompt.wav")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", cand["wav"], "-ss", f"{a:.2f}", "-to", f"{b:.2f}",
                    "-af", "highpass=f=70,loudnorm=I=-18", "-ar", "16000", dst], check=True)
    return dst, text


def main():
    found = candidates()
    print(f"мужских голосов найдено: {len(found)}")
    seen, pick = set(), []
    for c in sorted(found, key=lambda c: -c["spread"]):  # самые «живые» интонации первыми
        if c["ident"] in seen:
            continue
        seen.add(c["ident"])
        pick.append(c)
        if len(pick) >= N_PICK + 2:
            break
    import soundfile as sf
    import torch
    import whisper
    from cosyvoice.cli.cosyvoice import AutoModel
    torch.set_num_threads(os.cpu_count() or 4)
    asr = whisper.load_model("small")
    model = AutoModel(model_dir="pretrained_models/Fun-CosyVoice3-0.5B")
    report, n = [], 0
    for c in pick:
        if n >= N_PICK:
            break
        pr = prompt_from(c, asr)
        if not pr:
            continue
        prompt_wav, prompt_txt = pr
        n += 1
        parts = [j["tts_speech"] for j in model.inference_zero_shot(
            TEXT, "You are a helpful assistant.<|endofprompt|>" + prompt_txt, prompt_wav,
            stream=False, text_frontend=False)]
        audio = torch.cat(parts, dim=1).squeeze(0).cpu().numpy()
        raw = os.path.join(WORK, f"s{n}.wav")
        sf.write(raw, audio, model.sample_rate)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", raw, "-af", "loudnorm=I=-16:TP=-1.5", "-b:a", "160k",
                        os.path.join(OUT, f"{n:02d}_golos.mp3")], check=True)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", prompt_wav, "-b:a", "128k",
                        os.path.join(OUT, f"{n:02d}_obrazec_original.mp3")], check=True)
        line = (f"{n:02d}: {c['title']} — https://archive.org/details/{c['ident']} ({c['file']}), "
                f"высота {c['median']:.0f} Гц, живость {c['spread']:.2f}. Образец: «{prompt_txt}»")
        print(line)
        report.append(line)
        subprocess.run(["cp", prompt_wav, os.path.join(OUT, f"{n:02d}_prompt.wav")], check=True)
        with open(os.path.join(OUT, f"{n:02d}_prompt.txt"), "w", encoding="utf-8") as f:
            f.write(prompt_txt + "\n" + c["url"] + "\n")
    with open(os.path.join(OUT, "README.md"), "w", encoding="utf-8") as f:
        f.write("# Кандидаты голоса (LibriVox, общественное достояние)\n\n"
                + "\n".join("- " + r for r in report) + "\n")


if __name__ == "__main__":
    main()
