"""Build the Windows app folder with PyInstaller. Run on Windows (CI does): python tools/build_windows.py [--dev] [--no-login]

Result: dist/Vaelo/Vaelo.exe (+ its files). tools/windows/vaelo.iss then wraps that folder into the Setup .exe.
Telegram API credentials: TGDRIVE_API_ID / TGDRIVE_API_HASH (environment) or a git-ignored .env, same as the Mac build.
--no-login  build WITHOUT real credentials, only to check the packaging (the app cannot log in; never ship it).
--dev       separate folders, drive letter W:, so it can sit next to a real install."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
pkg = ROOT / "tgdrive"
dev, nologin = "--dev" in sys.argv, "--no-login" in sys.argv
name = "VaeloDev" if dev else "Vaelo"
tmp_files = []


def write(fname, text):
    p = pkg / fname
    p.write_text(text)
    tmp_files.append(p)


def credentials() -> dict:
    env = {}
    if os.environ.get("TGDRIVE_API_ID") and os.environ.get("TGDRIVE_API_HASH"):
        return {"API_ID": os.environ["TGDRIVE_API_ID"], "API_HASH": os.environ["TGDRIVE_API_HASH"]}
    envfile = ROOT / ".env"
    if envfile.exists():
        for line in envfile.read_text().splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                env[k.strip().replace("TGDRIVE_", "", 1)] = v.strip().strip('"').strip("'")
    return env


def make_icon() -> Path:
    from PIL import Image
    out = ROOT / "build" / "windows"
    out.mkdir(parents=True, exist_ok=True)
    ico = out / "vaelo.ico"
    img = Image.open(ROOT / "design" / "assets" / "app-icon-1024.png").convert("RGBA")
    img.save(ico, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    return ico


try:
    env = credentials()
    if nologin:
        print("WARNING: building WITHOUT Telegram credentials (--no-login). This build cannot log in.")
        env = {"API_ID": "1", "API_HASH": "0" * 32}
    elif not (env.get("API_ID") and env.get("API_HASH")):
        sys.exit("Telegram API credentials missing. Set TGDRIVE_API_ID / TGDRIVE_API_HASH (environment) or a git-ignored .env.\n"
                 "A free pair comes from https://my.telegram.org . For a packaging check only, use --no-login.")
    write("_secrets_build.py", f"API_ID = {int(env['API_ID'])}\nAPI_HASH = {env['API_HASH']!r}\n")
    write("_build_flags.py", f"DEV = {dev}\nKEYCHAIN_SERVICE = {'Vaelo-devapp' if dev else None!r}\n")
    ico = make_icon()
    sep = os.pathsep                                    # ';' on Windows
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--windowed", "--python-option", "X utf8", "--name", name,   # utf-8 everywhere, like the Mac "--icon", str(ico),
           "--add-data", f"{pkg / 'ui'}{sep}tgdrive/ui",
           "--hidden-import", "keyring.backends.Windows", "--hidden-import", "cryptg", "--hidden-import", "mfusepy",
           "--hidden-import", "pystray._win32", "--hidden-import", "tgdrive._secrets_build", "--hidden-import", "tgdrive._build_flags",
           "--copy-metadata", "keyring", "--collect-all", "webview", "--collect-all", "pythonnet", "--collect-all", "clr_loader",
           "--distpath", str(ROOT / "dist"), "--workpath", str(ROOT / "build" / "win-work"), "--specpath", str(ROOT / "build" / "win-work"),
           str(ROOT / "run_tgdrive.py")]
    subprocess.run(cmd, check=True, cwd=ROOT)
    exe = ROOT / "dist" / name / f"{name}.exe"
    if not exe.exists():
        sys.exit(f"build finished but {exe} is missing")
    print(f"built {exe} ({exe.stat().st_size / 1e6:.1f} MB)")
finally:
    for p in tmp_files:                                 # never leave the credentials lying in the source folder
        p.unlink(missing_ok=True)
