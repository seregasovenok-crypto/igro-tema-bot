"""Тест озвучки CosyVoice 3 (без видеокарты). Запускается из корня клона CosyVoice."""
import asyncio
import os
import subprocess
import sys
import time

sys.path.insert(0, os.getcwd())
sys.path.append(os.path.join(os.getcwd(), "third_party/Matcha-TTS"))
OUT = os.environ.get("OUT", "/tmp/cv_out")
os.makedirs(OUT, exist_ok=True)

PROMPT_TEXT = "Привет! Это короткий пример моего голоса для озвучки игровых новостей."
RAW = ("Халява и горячие скидки дня! Hunt: Showdown 1896 в Steam со скидкой 65 процентов, "
       "сейчас всего 566 рублей. The Spell Brigade отдают за 220 рублей. "
       "А Warhammer 40,000: Dawn of War 4 вышла в ранний доступ. "
       "Подписывайся, чтобы не пропустить халяву!")
FIXED = ("Халява и горячие скидки дня! Hunt: Showdown тысяча восемьсот девяносто шесть в Steam со скидкой "
         "шестьдесят пять процентов, сейчас всего пятьсот шестьдесят шесть рублей. "
         "The Spell Brigade отдают за двести двадцать рублей. "
         "А Warhammer сорок тысяч: Dawn of War четыре вышла в ранний доступ. "
         "Подписывайся, чтобы не пропустить халяву!")


def make_prompt():
    """Образец голоса: если есть свой файл voice_prompt.wav (+ voice_prompt.txt), берём его,
    иначе для теста делаем образец голосом Microsoft."""
    own = os.environ.get("VOICE_PROMPT")
    if own and os.path.exists(own):
        txt = open(own.rsplit(".", 1)[0] + ".txt", encoding="utf-8").read().strip()
        dst = os.path.join(OUT, "prompt.wav")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", own, "-ac", "1", "-ar", "16000", dst], check=True)
        return dst, txt
    import edge_tts
    mp3 = os.path.join(OUT, "prompt.mp3")
    asyncio.run(edge_tts.Communicate(PROMPT_TEXT, "ru-RU-DmitryNeural").save(mp3))
    dst = os.path.join(OUT, "prompt.wav")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", mp3, "-ac", "1", "-ar", "16000", dst], check=True)
    return dst, PROMPT_TEXT


def main():
    import torch
    from cosyvoice.cli.cosyvoice import AutoModel
    torch.set_num_threads(os.cpu_count() or 4)
    t0 = time.time()
    model = AutoModel(model_dir="pretrained_models/Fun-CosyVoice3-0.5B")
    print(f"модель загружена за {time.time() - t0:.0f} с")
    prompt_wav, prompt_txt = make_prompt()
    report = []
    for name, text, fe in (("01_cosyvoice_kak_est", RAW, False), ("02_cosyvoice_chisla_slovami", FIXED, False)):
        t = time.time()
        parts = [j["tts_speech"] for j in model.inference_zero_shot(
            text, "You are a helpful assistant.<|endofprompt|>" + prompt_txt, prompt_wav,
            stream=False, text_frontend=fe)]
        audio = torch.cat(parts, dim=1)
        wav = os.path.join(OUT, name + ".wav")
        import soundfile as sf
        sf.write(wav, audio.squeeze(0).cpu().numpy(), model.sample_rate)
        dur = audio.shape[1] / model.sample_rate
        took = time.time() - t
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", wav, "-af", "loudnorm=I=-16:TP=-1.5",
                        "-b:a", "160k", os.path.join(OUT, name + ".mp3")], check=True)
        os.remove(wav)
        line = f"{name}: аудио {dur:.1f} с, генерация {took:.0f} с ({took / max(dur, 0.1):.1f}x)"
        print(line)
        report.append(line)
    with open(os.path.join(OUT, "README.md"), "w", encoding="utf-8") as f:
        f.write("# CosyVoice 3, тест на GitHub без видеокарты\n\n" + "\n".join("- " + r for r in report) + "\n")


if __name__ == "__main__":
    main()
