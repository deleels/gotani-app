# Running GoTani locally · Menjalankan GoTani secara lokal

[English](#english) · [Bahasa Indonesia](#bahasa-indonesia)

---

## English

### Fastest way

| You have | Do this |
|---|---|
| Windows, no Python | Download `gotani-<version>-windows.zip` from the GitHub **Releases** page, unzip it anywhere, open the folder and double-click **`Start-GoTani.bat`**. It brings its own Python; nothing is installed on the computer. |
| Windows with Python 3.12+ | Double-click **`Start-GoTani.bat`** in the project folder. |
| macOS / Linux with Python 3.12+ | In a terminal inside the project folder: `./start.sh` |

The first run asks: **1** = demo data (press Enter), **2** = clean start with your own owner account. It then opens http://127.0.0.1:8000 and the login page lists the demo accounts (click one to fill it in; password `gotani-demo-2026`). Keep the black window open while using the app; close it to stop. Next time, double-click again: your data is kept (in `db.sqlite3` in that folder; copy it to back up). Forgot a password? Double-click **`Reset-Password.bat`** (macOS / Linux: `./start.sh --reset-password`). If Windows shows "Windows protected your PC", click **More info → Run anyway** (the script is plain text you can read).

The rest of this guide does the same steps by hand.

### Manual steps

These steps run GoTani on one computer with SQLite. No database server, Node.js or internet account is needed. An internet connection is needed once to install the Python packages, and later only for the map tiles and the weather.

#### 1. Requirements

- **Python 3.12 or newer.** Check with `python --version` (Windows: `py --version`). Download from https://www.python.org/downloads/ and, on Windows, tick **"Add python.exe to PATH"** during install.
- About 300 MB of free disk space for the packages.

#### 2. Get the project

Unzip the submitted archive (or `git clone` the repository) and open a terminal **inside the project folder**, the folder that contains `manage.py`.

#### 3. Create a virtual environment and install packages

Windows (PowerShell):

```powershell
py -3.12 -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

macOS / Linux:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

If PowerShell refuses to run `activate` ("running scripts is disabled"), run this once and try again:

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

#### 4. Create the settings file

Windows: `copy .env.example .env` · macOS / Linux: `cp .env.example .env`

The defaults are fine for local use: debug on, SQLite database (`db.sqlite3`, created automatically), demo password `gotani-demo-2026`. Do not set `DATABASE_URL` unless you want PostgreSQL.

#### 5. Create the database

```powershell
python manage.py migrate
python manage.py createcachetable
```

Then choose **one** of the two ways to start:

**A. Clean start** (your own farm, no data). Create the first account; it acts as the owner:

```powershell
python manage.py createsuperuser
```

Enter a username and a password (the email can be left blank).

**B. Demo data** (to try every feature with realistic data):

```powershell
python manage.py seed_demo --only ATP
```

This takes about a minute and fills the demo farm **ATP IPB · Think Fresh** with 90 days of data: crops, work reports, harvests, stock, about 180 cashier sales, invoices and payments. It is safe to run again. Do not run it on a database you use for real work.

Optional check that every stock lot matches its ledger:

```powershell
python manage.py check_mass_balance
```

#### 6. Start the server

```powershell
python manage.py runserver
```

Open **http://127.0.0.1:8000** in a browser. Stop the server with `Ctrl+C`.

#### 7. Sign in

**Clean start (A):** sign in with the account from `createsuperuser`. Then:

1. **Pengaturan** (Settings): rename the farm (it starts as "GoTani Farm"), set the address, location and logo.
2. **Staf** (Staff): add your managers, workers and cashiers. New accounts get the temporary password `gotani123` and must choose their own at first sign-in.
3. **Lingkungan & Siklus**: add your growing environments, varieties and the first crop cycle. Set selling prices under **Stok Hasil Panen → Harga** before using the cashier.

**Demo data (B):** all accounts use the password **`gotani-demo-2026`** (the `DEMO_PASSWORD` value in `.env`).

| Username | Role | What to look at |
|---|---|---|
| `owner` | Owner | Everything, including staff and settings |
| `manager` | Manager | Expense approval, voids, invoices, payments, analytics |
| `worker` | Worker | Field work, harvests, spoilage; no money figures |
| `cashier` | Cashier | Cashier (POS) only |

The interface is in Indonesian; use the **ID / EN** switch in the top bar for English.

Suggested demo tour as `owner`: Ringkasan (home) → Lingkungan & Siklus → open a crop cycle → Laporan Kerja → Stok Hasil Panen → Kasir (open a shift, sell, print the receipt) → Grosir (invoices) → Analitik → Telusuri.

The Django admin is at http://127.0.0.1:8000/admin/ (an owner sees its farm's records; a `createsuperuser` account sees everything).

#### 8. Run the tests (optional)

```powershell
python manage.py test
```

The two concurrency tests need PostgreSQL and are reported as skipped on SQLite; that is expected.

### Optional features

- **Satellite indices (NDVI):** need a free key from agromonitoring.com. Sign in as the owner and paste it in Pengaturan → Satelit (or set `AGRO_API_KEY=...` in `.env` for every farm). Without it the satellite cards say so and the rest of the app works normally.
- **Weather and map tiles** load from free public services (Open-Meteo, Esri) and need internet. Offline, those panels show a "cannot load" message.

### Troubleshooting

| Problem | Fix |
|---|---|
| `python` / `py` not found | Install Python 3.12+ with "Add to PATH", then open a new terminal. |
| `No module named django` | The virtual environment is not active. Run `.venv\Scripts\activate` (Windows) or `source .venv/bin/activate` again. |
| `no such table: gotani_cache` | Run `python manage.py createcachetable`. |
| `no such table ...` (other) | Run `python manage.py migrate`. |
| Login fails | With demo data, run `python manage.py seed_demo --only ATP` again; check that `.env` exists and has `DEMO_PASSWORD=gotani-demo-2026`. Without `.env` the demo password is `gotani123` and the app asks for a new password after login. For a forgotten password, double-click `Reset-Password.bat` or run `python manage.py changepassword <username>`. |
| Port 8000 in use | `python manage.py runserver 8001`, then open http://127.0.0.1:8001 |
| Start over with fresh data | Stop the server, delete `db.sqlite3`, repeat step 5. |

---

## Bahasa Indonesia

### Cara tercepat

| Anda punya | Lakukan |
|---|---|
| Windows, tanpa Python | Unduh `gotani-<versi>-windows.zip` dari halaman **Releases** GitHub, ekstrak di mana saja, buka foldernya lalu klik dua kali **`Start-GoTani.bat`**. Python sudah disertakan; tidak ada yang dipasang di komputer. |
| Windows dengan Python 3.12+ | Klik dua kali **`Start-GoTani.bat`** di folder proyek. |
| macOS / Linux dengan Python 3.12+ | Di terminal dalam folder proyek: `./start.sh` |

Saat pertama dijalankan akan ditanya: **1** = data demo (tekan Enter), **2** = mulai bersih dengan akun pemilik sendiri. Lalu http://127.0.0.1:8000 terbuka dan halaman masuk menampilkan akun demo (klik salah satu untuk mengisi; sandi `gotani-demo-2026`). Biarkan jendela hitam tetap terbuka selama memakai aplikasi; tutup untuk berhenti. Lain kali cukup klik dua kali lagi: data tetap tersimpan (di `db.sqlite3` dalam folder itu; salin file itu untuk cadangan). Lupa sandi? Klik dua kali **`Reset-Password.bat`** (macOS / Linux: `./start.sh --reset-password`). Jika Windows menampilkan "Windows protected your PC", klik **More info → Run anyway** (skripnya berupa teks biasa yang bisa dibaca).

Bagian selanjutnya melakukan langkah yang sama secara manual.

### Langkah manual

Langkah ini menjalankan GoTani di satu komputer dengan SQLite. Tidak perlu server database, Node.js, atau akun internet apa pun. Koneksi internet dibutuhkan sekali untuk memasang paket Python, dan setelahnya hanya untuk ubin peta dan cuaca.

#### 1. Kebutuhan

- **Python 3.12 atau lebih baru.** Cek dengan `python --version` (Windows: `py --version`). Unduh dari https://www.python.org/downloads/ dan, di Windows, centang **"Add python.exe to PATH"** saat instalasi.
- Ruang disk kosong sekitar 300 MB untuk paket.

#### 2. Ambil proyek

Ekstrak arsip yang dikumpulkan (atau `git clone` repositorinya) lalu buka terminal **di dalam folder proyek**, yaitu folder yang berisi `manage.py`.

#### 3. Buat virtual environment dan pasang paket

Windows (PowerShell):

```powershell
py -3.12 -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

macOS / Linux:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Jika PowerShell menolak menjalankan `activate` ("running scripts is disabled"), jalankan sekali perintah ini lalu coba lagi:

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

#### 4. Buat file pengaturan

Windows: `copy .env.example .env` · macOS / Linux: `cp .env.example .env`

Nilai bawaannya sudah cocok untuk pemakaian lokal: mode debug aktif, database SQLite (`db.sqlite3`, dibuat otomatis), sandi demo `gotani-demo-2026`. Jangan isi `DATABASE_URL` kecuali ingin memakai PostgreSQL.

#### 5. Buat database

```powershell
python manage.py migrate
python manage.py createcachetable
```

Lalu pilih **salah satu** dari dua cara mulai:

**A. Mulai bersih** (kebun sendiri, tanpa data). Buat akun pertama; akun ini berperan sebagai pemilik:

```powershell
python manage.py createsuperuser
```

Isi username dan sandi (email boleh dikosongkan).

**B. Data demo** (untuk mencoba semua fitur dengan data realistis):

```powershell
python manage.py seed_demo --only ATP
```

Butuh sekitar satu menit dan mengisi kebun demo **ATP IPB · Think Fresh** dengan data 90 hari: tanaman, laporan kerja, panen, stok, sekitar 180 transaksi kasir, invoice dan pembayaran. Aman dijalankan ulang. Jangan jalankan di database yang dipakai untuk pekerjaan sungguhan.

Pemeriksaan opsional bahwa setiap lot stok cocok dengan buku besarnya:

```powershell
python manage.py check_mass_balance
```

#### 6. Jalankan server

```powershell
python manage.py runserver
```

Buka **http://127.0.0.1:8000** di browser. Hentikan server dengan `Ctrl+C`.

#### 7. Masuk

**Mulai bersih (A):** masuk dengan akun dari `createsuperuser`. Lalu:

1. **Pengaturan**: ganti nama kebun (awalnya "GoTani Farm"), isi alamat, lokasi dan logo.
2. **Staf**: tambahkan manajer, pekerja dan kasir. Akun baru mendapat sandi sementara `gotani123` dan wajib menggantinya saat pertama masuk.
3. **Lingkungan & Siklus**: tambahkan lingkungan tumbuh, varietas dan siklus tanam pertama. Isi harga jual di **Stok Hasil Panen → Harga** sebelum memakai kasir.

**Data demo (B):** semua akun memakai sandi **`gotani-demo-2026`** (nilai `DEMO_PASSWORD` di `.env`).

| Username | Peran | Yang bisa dilihat |
|---|---|---|
| `owner` | Pemilik | Semua fitur, termasuk staf dan pengaturan |
| `manager` | Manajer | Persetujuan biaya, pembatalan, invoice, pembayaran, analitik |
| `worker` | Pekerja | Pekerjaan lapangan, panen, susut; tanpa angka uang |
| `cashier` | Kasir | Hanya kasir (POS) |

Tampilan berbahasa Indonesia; pakai tombol **ID / EN** di bilah atas untuk bahasa Inggris.

Saran tur demo sebagai `owner`: Ringkasan → Lingkungan & Siklus → buka satu siklus tanam → Laporan Kerja → Stok Hasil Panen → Kasir (buka shift, jual, cetak struk) → Grosir (invoice) → Analitik → Telusuri.

Admin Django ada di http://127.0.0.1:8000/admin/ (pemilik melihat data kebunnya; akun `createsuperuser` melihat semuanya).

#### 8. Jalankan pengujian (opsional)

```powershell
python manage.py test
```

Dua uji konkurensi butuh PostgreSQL dan tercatat sebagai dilewati (skipped) di SQLite; itu wajar.

### Fitur opsional

- **Indeks satelit (NDVI):** butuh kunci gratis dari agromonitoring.com. Masuk sebagai pemilik lalu tempel di Pengaturan → Satelit (atau isi `AGRO_API_KEY=...` di `.env` untuk semua kebun). Tanpa kunci, kartu satelit menjelaskannya dan bagian lain aplikasi tetap berjalan normal.
- **Cuaca dan ubin peta** dimuat dari layanan publik gratis (Open-Meteo, Esri) dan butuh internet. Saat offline, panel tersebut menampilkan pesan "tidak dapat memuat".

### Pemecahan masalah

| Masalah | Solusi |
|---|---|
| `python` / `py` tidak ditemukan | Pasang Python 3.12+ dengan "Add to PATH", lalu buka terminal baru. |
| `No module named django` | Virtual environment belum aktif. Jalankan lagi `.venv\Scripts\activate` (Windows) atau `source .venv/bin/activate`. |
| `no such table: gotani_cache` | Jalankan `python manage.py createcachetable`. |
| `no such table ...` (lainnya) | Jalankan `python manage.py migrate`. |
| Gagal masuk | Dengan data demo, jalankan lagi `python manage.py seed_demo --only ATP`; pastikan `.env` ada dan berisi `DEMO_PASSWORD=gotani-demo-2026`. Tanpa `.env` sandi demo adalah `gotani123` dan aplikasi meminta sandi baru setelah masuk. Untuk sandi yang lupa, klik dua kali `Reset-Password.bat` atau jalankan `python manage.py changepassword <username>`. |
| Port 8000 sedang dipakai | `python manage.py runserver 8001`, lalu buka http://127.0.0.1:8001 |
| Mulai ulang dengan data baru | Hentikan server, hapus `db.sqlite3`, ulangi langkah 5. |
