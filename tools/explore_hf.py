from huggingface_hub import HfApi
api = HfApi()
files = api.list_repo_files("fsicoli/common_voice_17_0", repo_type="dataset")
print("всего файлов", len(files))
for f in files:
    if "/ru" in f or f.startswith("ru") or "_ru" in f or f.count("/") < 1:
        print("F", f)
