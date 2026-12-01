"""Образцы 2: произношение английских названий игр, цифр и ударений.

Сравниваем на одном и том же тексте:
  - Дмитрий как сейчас;
  - Дмитрий с исправлениями: названия транскрипцией по-русски, числа словами, ударения знаком;
  - многоязычные голоса Microsoft, которые сами читают английские вставки по-английски.
"""
import asyncio
import os
import subprocess
import traceback

RAW = ("Халява и горячие скидки дня! Hunt: Showdown 1896 в Steam со скидкой 65 процентов, "
       "сейчас всего 566 рублей. The Spell Brigade отдают за 220 рублей. "
       "А Warhammer 40,000: Dawn of War 4 вышла в ранний доступ. "
       "Подписывайся, чтобы не пропустить халяву!")
FIXED = ("Халява и горячие скидки дня! Хант Шоудаун тысяча восемьсот девяносто шесть в Стиме со скидкой "
         "шестьдесят пять процентов, сейчас всего пятьсот шестьдесят шесть рублей. "
         "Зэ Спэлл Бригэйд отдают за двести двадцать рублей. "
         "А Вархаммер сорок тысяч: Дон оф Вор четыре вышла в ра́нний до́ступ. "
         "Подпи́сывайся, чтобы не пропусти́ть халя́ву!")
OUT = "samples2"
os.makedirs(OUT, exist_ok=True)
made = []


def save(name, voice, text, label, rate="+8%"):
    import edge_tts
    raw = os.path.join(OUT, f"{name}.raw.mp3")

    async def go():
        await edge_tts.Communicate(text, voice, rate=rate).save(raw)
    asyncio.run(go())
    dst = os.path.join(OUT, f"{name}.mp3")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", raw, "-af", "loudnorm=I=-16:TP=-1.5",
                    "-ar", "44100", "-ac", "2", "-b:a", "160k", dst], check=True)
    os.remove(raw)
    made.append((name, label))
    print("OK", name)


TASKS = [
    ("01_dmitry_kak_seichas", "ru-RU-DmitryNeural", RAW, "Дмитрий, как сейчас"),
    ("02_dmitry_ispravlen", "ru-RU-DmitryNeural", FIXED, "Дмитрий + названия по-русски, числа словами, ударения"),
    ("03_andrew_multi", "en-US-AndrewMultilingualNeural", RAW, "Andrew (многоязычный, мужской)"),
    ("04_brian_multi", "en-US-BrianMultilingualNeural", RAW, "Brian (многоязычный, мужской)"),
    ("05_florian_multi", "de-DE-FlorianMultilingualNeural", RAW, "Florian (многоязычный, мужской)"),
    ("06_ava_multi", "en-US-AvaMultilingualNeural", RAW, "Ava (многоязычная, женский)"),
    ("07_emma_multi", "en-US-EmmaMultilingualNeural", RAW, "Emma (многоязычная, женский)"),
    ("08_svetlana_ispravlen", "ru-RU-SvetlanaNeural", FIXED, "Светлана + исправления"),
]
for name, voice, text, label in TASKS:
    try:
        save(name, voice, text, label)
    except Exception:  # noqa: BLE001
        print("FAIL", name)
        traceback.print_exc()

with open(os.path.join(OUT, "README.md"), "w", encoding="utf-8") as f:
    f.write("# Образцы произношения\n\n" + "\n".join(f"- `{n}.mp3`: {l}" for n, l in made) + "\n")
print("готово:", len(made))
