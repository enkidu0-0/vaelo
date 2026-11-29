"""Build the .app with PyInstaller. Usage: .venv/bin/python tools/build_app.py [--dev] [--dmg] [--out DIR]
--dmg  = (release builds) also make dist/Vaelo-<version>.dmg with the app and an Applications shortcut.
--dev  = a dev build: bakes in dev mode (separate folders/mount/Keychain service, mount ~/Vaelo-dev) and the API
         credentials from the environment or ./.env. The temporary files holding them are deleted after the build."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
dev = "--dev" in sys.argv
out = str(ROOT / "dist")
if "--out" in sys.argv:                                    # build somewhere else (e.g. to test without touching dist/)
    out = sys.argv[sys.argv.index("--out") + 1]
pkg = ROOT / "tgdrive"
tmp_files = []


def write(name, text):
    p = pkg / name
    p.write_text(text)
    tmp_files.append(p)


try:
    env = {}
    if os.environ.get("TGDRIVE_API_ID") and os.environ.get("TGDRIVE_API_HASH"):
        env = {"API_ID": os.environ["TGDRIVE_API_ID"], "API_HASH": os.environ["TGDRIVE_API_HASH"]}
    else:                                                      # a git-ignored .env in the project folder
        for envfile in (ROOT / ".env",):
            if envfile.exists():
                for line in envfile.read_text().splitlines():
                    if "=" in line and not line.startswith("#"):
                        k, v = line.split("=", 1)
                        k = k.strip().replace("TGDRIVE_", "", 1)
                        env[k] = v.strip().strip('"').strip("'")
                break
    if not (env.get("API_ID") and env.get("API_HASH")):
        sys.exit("Telegram API credentials missing. Get a free API id/hash at https://my.telegram.org and put them in\n"
                 "TGDRIVE_API_ID / TGDRIVE_API_HASH (environment variables) or in a git-ignored .env file in the project folder.")
    write("_secrets_build.py", f"API_ID = {int(env['API_ID'])}\nAPI_HASH = {env['API_HASH']!r}\n")
    write("_build_flags.py", f"DEV = {dev}\nKEYCHAIN_SERVICE = {'Vaelo-devapp' if dev else None!r}\n")
    name = "VaeloDev" if dev else "Vaelo"
    cmd = [str(ROOT / ".venv/bin/pyinstaller"), "--noconfirm", "--windowed", "--name", name,
           "--osx-bundle-identifier", "app.vaelo.dev" if dev else "app.vaelo",
           "--icon", str(ROOT / "design/assets/AppIcon.icns"),
           "--add-data", f"{pkg / 'ui'}:tgdrive/ui",
           "--hidden-import", "keyring.backends.macOS", "--hidden-import", "cryptg", "--hidden-import", "mfusepy",
           "--hidden-import", "tgdrive._secrets_build", "--hidden-import", "tgdrive._build_flags",
           "--copy-metadata", "keyring", "--collect-submodules", "webview",
           "--distpath", out, "--workpath", str(ROOT / "build"), "--specpath", str(ROOT / "build"),
           str(ROOT / "run_tgdrive.py")]
    subprocess.run(cmd, check=True, cwd=ROOT)
    app = Path(out) / f"{name}.app"
    # Info.plist: version, minimum macOS, category, copyright (PyInstaller only writes the basics)
    import plistlib
    sys.path.insert(0, str(ROOT))
    from tgdrive import __version__
    plist_path = app / "Contents" / "Info.plist"
    info = plistlib.loads(plist_path.read_bytes())
    info.update(CFBundleShortVersionString=__version__, CFBundleVersion=__version__, LSMinimumSystemVersion="13.0",
                LSApplicationCategoryType="public.app-category.utilities",
                NSHumanReadableCopyright="Vaelo - encrypted Finder drive on your own Telegram account",
                CFBundleDisplayName="Vaelo Dev" if dev else "Vaelo")
    plist_path.write_bytes(plistlib.dumps(info))
    # The native Finder drive: the extension goes in Contents/PlugIns, the helper that registers it in Contents/MacOS. Their ids
    # must match: the extension's id starts with the app's id, and both share one app group (see spike/fileprovider/build_parts.sh).
    host_id = "app.vaelo.dev" if dev else "app.vaelo"
    group = f"group.{host_id}"
    parts = ROOT / "build" / "native-parts"
    subprocess.run(["bash", str(ROOT / "spike/fileprovider/build_parts.sh"), host_id, f"{host_id}.fp", group, str(parts),
                    "Vaelo Dev" if dev else "Vaelo"], check=True, cwd=ROOT)
    plug = app / "Contents" / "PlugIns"
    plug.mkdir(exist_ok=True)
    shutil.rmtree(plug / "VaeloFPExt.appex", ignore_errors=True)
    shutil.copytree(parts / "VaeloFPExt.appex", plug / "VaeloFPExt.appex", symlinks=True)
    shutil.copy2(parts / "vaelo-fp-host", app / "Contents" / "MacOS" / "vaelo-fp-host")
    # Ad-hoc signing (no Apple account yet). NOT --deep: that would overwrite the entitlements of the nested
    # extension and helper; PyInstaller already signed its own binaries, so only the outer bundle needs sealing again.
    subprocess.run(["codesign", "--force", "--sign", "-", "--entitlements", str(parts / "app.entitlements"), str(app)], check=True)
    subprocess.run(["codesign", "--verify", "--deep", "--strict", str(app)], check=True)
    print("built", app, "version", __version__)
    if "--dmg" in sys.argv and not dev:                                           # a disk image to hand to other people
        stage = Path(out) / "dmg-stage"
        shutil.rmtree(stage, ignore_errors=True)
        stage.mkdir(parents=True)
        subprocess.run(["ditto", str(app), str(stage / app.name)], check=True)
        (stage / "Applications").symlink_to("/Applications")
        dmg = Path(out) / f"Vaelo-{__version__}.dmg"
        dmg.unlink(missing_ok=True)
        subprocess.run(["hdiutil", "create", "-volname", "Vaelo", "-srcfolder", str(stage), "-ov", "-format", "UDZO", str(dmg)],
                       check=True, capture_output=True)
        shutil.rmtree(stage, ignore_errors=True)
        sha = subprocess.run(["shasum", "-a", "256", str(dmg)], capture_output=True, text=True).stdout.split()[0]
        print("disk image", dmg, f"({dmg.stat().st_size / 1e6:.0f} MB)\nsha256", sha)
finally:
    for p in tmp_files:
        p.unlink(missing_ok=True)                              # never leave the API hash lying in the source tree
