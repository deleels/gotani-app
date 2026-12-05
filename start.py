"""Start GoTani on this computer: one command, nothing to set up by hand.

    Windows: double-click "Start-GoTani.bat"     macOS / Linux: ./start.sh     or: python start.py

First run: creates .venv and installs the packages (skipped in the portable Windows zip, which ships
its own Python), creates .env and the database, and asks for demo data or a clean start.
Every run: applies new migrations, starts the server and opens the browser. Stop with Ctrl+C.
"""

import hashlib
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv"
PORTABLE = ROOT / "python"
MIN_PY = (3, 12)


def say(id_text, en_text=None):
    print(f"  {id_text}" + (f"  /  {en_text}" if en_text else ""), flush=True)


def fail(id_text, en_text):
    print()
    say("GAGAL: " + id_text, "FAILED: " + en_text)
    sys.exit(1)


def venv_python():
    return VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def in_app_python():
    """True when this interpreter is the project's .venv or the portable Python."""
    exe = Path(sys.executable).resolve()
    return Path(sys.prefix).resolve() == VENV.resolve() or exe.parent == PORTABLE.resolve()


def ensure_venv():
    """Create .venv and install requirements.txt when missing or changed, then re-run inside it."""
    req = (ROOT / "requirements.txt").read_bytes()
    stamp = VENV / ".gotani-requirements"
    digest = hashlib.sha256(req).hexdigest()
    if not venv_python().exists():
        say("Membuat lingkungan Python (.venv)...", "Creating the Python environment (.venv)...")
        if subprocess.call([sys.executable, "-m", "venv", str(VENV)]) != 0:
            fail("tidak bisa membuat .venv.", "could not create .venv.")
    if not stamp.exists() or stamp.read_text().strip() != digest:
        say("Memasang paket (sekali saja, butuh internet, beberapa menit)...",
            "Installing packages (once, needs internet, a few minutes)...")
        cmd = [str(venv_python()), "-m", "pip", "install", "--disable-pip-version-check", "-q",
               "-r", str(ROOT / "requirements.txt")]
        if subprocess.call(cmd) != 0:
            fail("pemasangan paket gagal. Cek koneksi internet lalu jalankan lagi.",
                 "package install failed. Check the internet connection and run again.")
        stamp.write_text(digest)
    os.environ["GOTANI_STARTED"] = "1"
    sys.exit(subprocess.call([str(venv_python()), str(ROOT / "start.py"), *sys.argv[1:]]))


def free_port(start=8000):
    for port in range(start, start + 20):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    fail("port 8000-8019 semuanya terpakai.", "ports 8000-8019 are all in use.")


def open_browser_when_ready(url, port):
    def wait():
        for _ in range(120):
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                    break
            except OSError:
                time.sleep(0.5)
        webbrowser.open(url)
    threading.Thread(target=wait, daemon=True).start()


def ask_start_mode():
    print()
    say("Database baru. Pilih cara mulai:", "New database. Choose how to start:")
    say("  [1] Data demo 90 hari (disarankan untuk mencoba)", "Demo data, 90 days (recommended to try it)")
    say("  [2] Mulai bersih, buat akun pemilik sendiri", "Clean start, create your own owner account")
    try:
        choice = input("  1 / 2 [1]: ").strip()
    except EOFError:
        choice = ""
    return "clean" if choice == "2" else "demo"


def main():
    os.chdir(ROOT)
    if not os.environ.get("GOTANI_STARTED"):
        print()
        print("  GoTani")
        print("  ------")
    if sys.version_info[:2] < MIN_PY:
        fail(f"butuh Python {MIN_PY[0]}.{MIN_PY[1]} atau lebih baru (ini {sys.version.split()[0]}).",
             f"needs Python {MIN_PY[0]}.{MIN_PY[1]} or newer (this is {sys.version.split()[0]}).")
    if not in_app_python():
        ensure_venv()

    env = ROOT / ".env"
    if not env.exists():
        shutil.copyfile(ROOT / ".env.example", env)
        say("File pengaturan .env dibuat.", "Settings file .env created.")

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    sys.path.insert(0, str(ROOT))
    import django
    from django.core.management import call_command

    django.setup()
    from django.contrib.auth import get_user_model

    say("Menyiapkan database...", "Preparing the database...")
    call_command("migrate", verbosity=0, interactive=False)
    call_command("createcachetable", verbosity=0)

    User = get_user_model()
    if not User.objects.exists():
        if ask_start_mode() == "demo":
            say("Mengisi data demo (sekitar satu menit)...", "Loading demo data (about a minute)...")
            call_command("seed_demo", only="ATP", verbosity=0)
        else:
            say("Buat akun pemilik (email boleh kosong).", "Create the owner account (email may be blank).")
            call_command("createsuperuser")
            if not User.objects.exists():
                say("Belum ada akun. Jalankan lagi untuk memilih ulang.", "No account yet. Run again to choose again.")

    port = free_port()
    url = f"http://127.0.0.1:{port}/"
    print()
    say(f"GoTani berjalan di {url}", f"GoTani is running at {url}")
    if User.objects.filter(username="owner").exists() and os.environ.get("DEMO_PASSWORD"):
        say(f"Akun demo: owner / {os.environ['DEMO_PASSWORD']}  (juga manager, worker, cashier)",
            "demo accounts")
    say("Tutup jendela ini atau tekan Ctrl+C untuk berhenti.", "Close this window or press Ctrl+C to stop.")
    print()
    if "--no-browser" not in sys.argv:
        open_browser_when_ready(url, port)
    call_command("runserver", f"127.0.0.1:{port}", use_reloader=False)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print()
        say("GoTani berhenti.", "GoTani stopped.")
