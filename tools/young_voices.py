"""Молодые мужские голоса из Mozilla Common Voice (CC0): берём дикторов 'teens'/'twenties',
склеиваем 3–4 их фразы в образец 10–16 с (текст фраз известен) и озвучиваем тестовый текст CosyVoice 3.
Запускается из корня клона CosyVoice."""
import csv
import os
import subprocess
import sys
import tarfile
from collections import defaultdict

import numpy as np

sys.path.insert(0, os.getcwd())
sys.path.append(os.path.join(os.getcwd(), "third_party/Matcha-TTS"))
sys.path.insert(0, os.path.join(os.environ.get("GITHUB_WORKSPACE", "."), "tools"))
from voice_candidates import TEXT, pitch_stats  # noqa: E402

OUT = os.environ.get("OUT", "/tmp/vc_out")
WORK = "/tmp/yv_work"
N_PICK = int(os.environ.get("N_PICK", "6"))
REPO = "fsicoli/common_voice_17_0"
os.makedirs(OUT, exist_ok=True)
os.makedirs(WORK, exist_ok=True)
csv.field_size_limit(10 ** 8)


def fetch(path):
    from huggingface_hub import hf_hub_download
    return hf_hub_download(REPO, path, repo_type="dataset", local_dir=WORK)


def speakers():
    by = defaultdict(list)
    for split in ("dev", "test"):
        tsv = fetch(f"transcript/ru/{split}.tsv")
        with open(tsv, encoding="utf-8") as f:
            for r in csv.DictReader(f, delimiter="\t", quoting=csv.QUOTE_NONE):
                g, age = (r.get("gender") or ""), (r.get("age") or "")
                if g.startswith("male") and age in ("teens", "twenties"):
                    by[(split, r["client_id"])].append((r["path"], r["sentence"], int(r.get("up_votes") or 0), age))
    return {k: v for k, v in by.items() if len(v) >= 3}


def main():
    spk = speakers()
    print("молодых мужских дикторов:", len(spk))
    need = defaultdict(set)
    for (split, cid), clips in spk.items():
        for p, *_ in sorted(clips, key=lambda c: -c[2])[:5]:
            need[split].add(p)
    for split in need:
        tar = fetch(f"audio/ru/{split}/ru_{split}_0.tar")
        with tarfile.open(tar) as t:
            for m in t.getmembers():
                if os.path.basename(m.name) in need[split]:
                    m.name = os.path.basename(m.name)
                    t.extract(m, os.path.join(WORK, "clips"))
    cands = []
    for (split, cid), clips in spk.items():
        clips = sorted(clips, key=lambda c: -c[2])[:5]
        wavs, texts, total = [], [], 0.0
        for k, (p, sent, _, age) in enumerate(clips):
            src = os.path.join(WORK, "clips", p)
            if not os.path.exists(src):
                continue
            dst = os.path.join(WORK, f"{cid[:10]}_{k}.wav")
            # обрезаем тишину по краям, 16 кГц моно
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", src, "-af",
                            "silenceremove=start_periods=1:start_threshold=-45dB,areverse,"
                            "silenceremove=start_periods=1:start_threshold=-45dB,areverse,apad=pad_dur=0.25",
                            "-ac", "1", "-ar", "16000", dst], check=True)
            dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
                                        "csv=p=0", dst], capture_output=True, text=True).stdout or 0)
            if total + dur > 16:
                break
            wavs.append(dst)
            texts.append(sent.strip())
            total += dur
        if total < 8 or len(wavs) < 2:
            continue
        lst = os.path.join(WORK, f"{cid[:10]}.txt")
        with open(lst, "w") as f:
            f.writelines(f"file '{w}'\n" for w in wavs)
        prompt = os.path.join(WORK, f"{cid[:10]}_prompt.wav")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst,
                        "-af", "highpass=f=70,afftdn=nf=-25,loudnorm=I=-18", "-ar", "16000", prompt], check=True)
        st = pitch_stats(prompt)
        if not st or not (85 <= st["median"] <= 165):
            continue
        # шум: уровень самых тихих кадров
        import soundfile as sf
        x, sr = sf.read(prompt)
        fr = np.array([np.sqrt((x[i:i + 640] ** 2).mean()) for i in range(0, len(x) - 640, 320)])
        noise = float(np.percentile(fr, 10))
        cands.append({"cid": cid, "age": clips[0][3], "prompt": prompt, "text": " ".join(texts), "dur": total,
                      "noise": noise, **st})
    print("годных образцов:", len(cands))
    # сначала чистые записи, среди них самые живые
    cands.sort(key=lambda c: c["noise"])
    pick = sorted(cands[:max(N_PICK * 3, 12)], key=lambda c: -c["spread"])[:N_PICK]
    import soundfile as sf
    import torch
    from cosyvoice.cli.cosyvoice import AutoModel
    torch.set_num_threads(os.cpu_count() or 4)
    model = AutoModel(model_dir="pretrained_models/Fun-CosyVoice3-0.5B")
    report = []
    for n, c in enumerate(pick, 1):
        parts = [j["tts_speech"] for j in model.inference_zero_shot(
            TEXT, "You are a helpful assistant.<|endofprompt|>" + c["text"], c["prompt"],
            stream=False, text_frontend=False)]
        audio = torch.cat(parts, dim=1).squeeze(0).cpu().numpy()
        raw = os.path.join(WORK, f"y{n}.wav")
        sf.write(raw, audio, model.sample_rate)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", raw, "-af", "loudnorm=I=-16:TP=-1.5", "-b:a", "160k",
                        os.path.join(OUT, f"{n:02d}_golos.mp3")], check=True)
        subprocess.run(["cp", c["prompt"], os.path.join(OUT, f"{n:02d}_prompt.wav")], check=True)
        with open(os.path.join(OUT, f"{n:02d}_prompt.txt"), "w", encoding="utf-8") as f:
            f.write(c["text"] + "\n")
        line = (f"{n:02d}: возраст {c['age']}, высота {c['median']:.0f} Гц, живость {c['spread']:.2f}, "
                f"шум {c['noise']:.4f}, образец {c['dur']:.1f} с. Текст: «{c['text']}»")
        print(line)
        report.append(line)
    with open(os.path.join(OUT, "README.md"), "w", encoding="utf-8") as f:
        f.write("# Молодые голоса (Mozilla Common Voice 17, CC0)\n\n" + "\n".join("- " + r for r in report) + "\n")


if __name__ == "__main__":
    main()
