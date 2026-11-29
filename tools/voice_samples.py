"""Образцы бесплатных голосов на одном тексте, чтобы выбрать на слух.

Результат: samples/*.mp3 (каждый голос) и samples/ALL.mp3 (все подряд с объявлением номера).
"""
import asyncio
import os
import subprocess
import sys
import traceback
import urllib.request

TEXT = ("Халява и горячие скидки дня! Hitman: Codename 47 в GOG со скидкой 90 процентов, "
        "сейчас всего 25 рублей. А No Rest for the Wicked готовят к открытому бета-тесту. "
        "Подписывайся, чтобы не пропустить халяву!")
OUT = "samples"
os.makedirs(OUT, exist_ok=True)
made = []


def to_mp3(src, name, label):
    dst = os.path.join(OUT, f"{name}.mp3")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", src, "-af", "loudnorm=I=-16:TP=-1.5",
                    "-ar", "44100", "-ac", "2", "-b:a", "160k", dst], check=True)
    made.append((name, label))
    print("OK", name)


def edge(name, voice, rate="+0%", pitch="+0Hz", label=""):
    import edge_tts
    path = os.path.join(OUT, f"{name}.raw.mp3")

    async def go():
        await edge_tts.Communicate(TEXT, voice, rate=rate, pitch=pitch).save(path)
    asyncio.run(go())
    to_mp3(path, name, label)


def silero(name, speaker, label):
    import torch
    model, _ = torch.hub.load("snakers4/silero-models", "silero_tts", language="ru", speaker="v4_ru", trust_repo=True)
    wav = model.apply_tts(text=TEXT.replace("Hitman: Codename 47", "Хитман Кодней сорок семь")
                          .replace("No Rest for the Wicked", "Ноу рест фо зе уикед")
                          .replace("GOG", "ГОГ").replace("90", "девяносто").replace("25", "двадцать пять"),
                          speaker=speaker, sample_rate=48000, put_accent=True, put_yo=True)
    import wave
    import numpy as np
    path = os.path.join(OUT, f"{name}.wav")
    data = (wav.numpy() * 32767).astype(np.int16)
    with wave.open(path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(48000); w.writeframes(data.tobytes())
    to_mp3(path, name, label)


def piper(name, voice, label):
    base = f"https://huggingface.co/rhasspy/piper-voices/resolve/main/ru/ru_RU/{voice}/medium/ru_RU-{voice}-medium"
    model = f"/tmp/{voice}.onnx"
    for ext in ("", ".json"):
        if not os.path.exists(model + ext):
            urllib.request.urlretrieve(base + ".onnx" + ext, model + ext)
    path = os.path.join(OUT, f"{name}.wav")
    subprocess.run([sys.executable, "-m", "piper", "-m", model, "-f", path], input=TEXT.encode(), check=True)
    to_mp3(path, name, label)


TASKS = [
    (edge, "01_edge_dmitry_now", "ru-RU-DmitryNeural", "+8%", "+0Hz", "Сейчас в ролике: Дмитрий (Microsoft)"),
    (edge, "02_edge_dmitry_energy", "ru-RU-DmitryNeural", "+15%", "+4Hz", "Дмитрий бодрее и быстрее"),
    (edge, "03_edge_svetlana", "ru-RU-SvetlanaNeural", "+10%", "+0Hz", "Светлана (Microsoft)"),
    (edge, "04_edge_dariya", "ru-RU-DariyaNeural", "+10%", "+0Hz", "Дария (Microsoft)"),
    (silero, "05_silero_aidar", "aidar", "Silero, Айдар"),
    (silero, "06_silero_eugene", "eugene", "Silero, Евгений"),
    (silero, "07_silero_xenia", "xenia", "Silero, Ксения"),
    (piper, "08_piper_dmitri", "dmitri", "Piper, Дмитрий"),
    (piper, "09_piper_denis", "denis", "Piper, Денис"),
    (piper, "10_piper_irina", "irina", "Piper, Ирина"),
]
for fn, name, *args in TASKS:
    try:
        fn(name, *args)
    except Exception:  # noqa: BLE001
        print("FAIL", name)
        traceback.print_exc()

with open(os.path.join(OUT, "README.md"), "w", encoding="utf-8") as f:
    f.write("# Образцы голосов\n\n" + "\n".join(f"- `{n}.mp3`: {l}" for n, l in made) + "\n")
for p in os.listdir(OUT):
    if ".raw." in p or p.endswith(".wav"):
        os.remove(os.path.join(OUT, p))
print("готово:", len(made))
