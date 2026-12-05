# GoTani

**Seed-to-sale agri-production and retail POS system** · *Sistem produksi pertanian dan kasir ritel dari benih sampai penjualan*

[English](#english) · [Bahasa Indonesia](#bahasa-indonesia)

**Try it in one click (Windows):** download `gotani-<version>-windows.zip` from [Releases](../../releases), unzip it, double-click `Start-GoTani.bat`. Nothing to install. Other systems and manual steps: **[RUN_LOCALLY.md](RUN_LOCALLY.md)**.

**Coba dengan satu klik (Windows):** unduh `gotani-<versi>-windows.zip` dari [Releases](../../releases), ekstrak, klik dua kali `Start-GoTani.bat`. Tidak perlu memasang apa pun. Sistem lain dan langkah manual: **[RUN_LOCALLY.md](RUN_LOCALLY.md)**.

---

## English

GoTani is a web application, built with Python and Django for an engineering programming class, that follows farm produce from planting to sale. It records the work done in the field, turns farm costs into a cost per kilogram at harvest, keeps stock per harvest lot, and sells that stock through a retail cashier (POS) and wholesale invoices.

### Main features

| Area | What it does |
|---|---|
| **Farm (Kebun)** | Growing environments (greenhouse, open field, hydroponic, screen house, shadenet), crop cycles that move through eight growth stages, work reports (fertilising, spraying, irrigation, scouting, planting, other tasks), pre-harvest checklist, harvest entry with two grades (HIGH / LOW). |
| **Farm inputs (Saprodi)** | Fertiliser, pesticide and seed stock with a moving average cost. Using an input on a crop deducts stock and becomes a cost of that crop automatically. |
| **Costing** | Approved expenses of a crop cycle are absorbed by the next harvest. The cost is split between grades by relative sales value, giving a cost of goods sold (COGS) per kg for each lot. |
| **Produce stock** | Every harvest creates stock lots. All stock changes go through one ledger, so the remaining kg of every lot always matches its history (mass balance). Spoilage and stock counts (opname) are recorded per lot. |
| **Cashier (POS)** | Cart in the browser, prices read on the server, first-in-first-out allocation to lots with row locks, printable receipts (58 mm thermal and A4), same-day void, cash shifts with a blind drawer count. |
| **Wholesale (Grosir)** | Buyers, invoices (draft, issued, void) with discount and shipping, payments split across invoices, buyer credit, ageing of receivables. |
| **Traceability** | Forward and backward trace from a harvest to every sale, and from a sale back to the crop cycle and its inputs. |
| **Analytics** | Revenue, COGS, gross margin, margin by variety and grade, spoilage, overhead, channel split (POS vs invoice), receivables. |
| **Map, weather, satellite** | Field polygons on a satellite map, weather forecast and spray-window advice (Open-Meteo), crop water need, optional NDVI satellite indices (Agromonitoring). |
| **Multi-farm, roles** | Several farms per account, four roles (Owner, Manager, Worker, Cashier), audit log, staff management, notifications bell. |
| **Language** | Indonesian by default, English per user (ID / EN switch in the top bar and on the login page). Installable as a PWA. |

### Tech stack

- Python 3.12, Django 6.1
- SQLite by default, PostgreSQL 16 supported (`DATABASE_URL`)
- Django templates, Tailwind CSS (prebuilt, no Node.js needed), Alpine.js, Chart.js, Leaflet

### Project layout

| Folder | Content |
|---|---|
| `config/` | Django settings and root URLs |
| `core/` | Farms, memberships, staff, app shell, notifications, audit log, shared static files |
| `farm/` | Varieties, growing environments, crop cycles, work reports, inputs, expenses, harvests, `seed_demo` command |
| `inventory/` | Products, stock lots, stock ledger, spoilage, stock counts, `check_mass_balance` command |
| `pos/` | Cashier, orders, receipts, shifts and cash drawer |
| `invoicing/` | Buyers, invoices, payments, payment accounts |
| `reports/` | Analytics and traceability |
| `geo/` | Map polygons, weather, satellite data |
| `templates/` | Page templates |
| `locale/` | English translation |

Business rules live in each app's `services.py`; views stay thin.

### Quick start

With Python 3.12+ installed, double-click `Start-GoTani.bat` (Windows) or run `./start.sh` (macOS / Linux): it installs everything, asks for demo data or a clean start, and opens the browser. Or by hand:

```powershell
py -3.12 -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
python manage.py migrate
python manage.py createcachetable
python manage.py createsuperuser
python manage.py runserver
```

Open http://127.0.0.1:8000 and sign in with the account you just created. To try the app with 90 days of demo data instead, run `python manage.py seed_demo --only ATP` in place of `createsuperuser` and sign in as `owner` / `gotani-demo-2026`. Full steps, first-time setup and troubleshooting: [RUN_LOCALLY.md](RUN_LOCALLY.md).

### Tests

```powershell
python manage.py test
python manage.py check_mass_balance
```

The two concurrency tests (two buyers racing for the last kg) need PostgreSQL and are skipped on SQLite. All external web services are mocked in tests.

### License

MIT. See [LICENSE](LICENSE).

---

## Bahasa Indonesia

GoTani adalah aplikasi web berbasis Python dan Django, dibuat untuk tugas mata kuliah pemrograman teknik, yang mengikuti hasil pertanian dari tanam sampai terjual. Aplikasi ini mencatat pekerjaan di lahan, mengubah biaya kebun menjadi biaya per kilogram saat panen, menyimpan stok per lot panen, lalu menjual stok itu lewat kasir ritel (POS) dan invoice grosir.

### Fitur utama

| Bagian | Fungsi |
|---|---|
| **Kebun** | Lingkungan tumbuh (greenhouse, lahan terbuka, hidroponik, screen house, paranet), siklus tanam dengan delapan tahap pertumbuhan, laporan kerja (pemupukan, pestisida, irigasi, pengamatan, penanaman, pekerjaan lain), checklist pra-panen, pencatatan panen dua grade (HIGH / LOW). |
| **Saprodi** | Stok pupuk, pestisida dan benih dengan harga rata-rata bergerak. Pemakaian saprodi pada tanaman otomatis mengurangi stok dan menjadi biaya tanaman tersebut. |
| **Perhitungan biaya** | Biaya yang sudah disetujui pada suatu siklus diserap oleh panen berikutnya. Biaya dibagi antar grade menurut nilai jual relatif, sehingga setiap lot punya HPP per kg. |
| **Stok hasil panen** | Setiap panen membuat lot stok. Semua perubahan stok lewat satu buku besar, sehingga sisa kg setiap lot selalu sama dengan riwayatnya (neraca massa). Susut dan stok opname dicatat per lot. |
| **Kasir (POS)** | Keranjang di browser, harga dibaca di server, alokasi FIFO ke lot dengan penguncian baris, struk cetak (thermal 58 mm dan A4), pembatalan di hari yang sama, shift kas dengan hitung laci tanpa melihat angka sistem. |
| **Grosir** | Pembeli, invoice (draf, terbit, batal) dengan diskon dan ongkos kirim, pembayaran yang dibagi ke beberapa invoice, saldo kredit pembeli, umur piutang. |
| **Telusuri** | Penelusuran maju dan mundur dari panen ke setiap penjualan, dan dari penjualan kembali ke siklus tanam dan saprodinya. |
| **Analitik** | Pendapatan, HPP, laba kotor, margin per varietas dan grade, susut, biaya umum, pembagian kanal (POS vs invoice), piutang. |
| **Peta, cuaca, satelit** | Poligon lahan di peta satelit, prakiraan cuaca dan saran waktu semprot (Open-Meteo), kebutuhan air tanaman, indeks satelit NDVI opsional (Agromonitoring). |
| **Banyak kebun, peran** | Beberapa kebun per akun, empat peran (Pemilik, Manajer, Pekerja, Kasir), log aktivitas, pengelolaan staf, lonceng notifikasi. |
| **Bahasa** | Bahasa Indonesia sebagai bawaan, bahasa Inggris per pengguna (tombol ID / EN di bilah atas dan halaman masuk). Bisa dipasang sebagai PWA. |

### Teknologi

- Python 3.12, Django 6.1
- SQLite secara bawaan, PostgreSQL 16 didukung (`DATABASE_URL`)
- Template Django, Tailwind CSS (sudah di-build, tidak perlu Node.js), Alpine.js, Chart.js, Leaflet

### Struktur proyek

| Folder | Isi |
|---|---|
| `config/` | Pengaturan Django dan URL utama |
| `core/` | Kebun, keanggotaan, staf, kerangka tampilan, notifikasi, log aktivitas, file statis bersama |
| `farm/` | Varietas, lingkungan tumbuh, siklus tanam, laporan kerja, saprodi, biaya, panen, perintah `seed_demo` |
| `inventory/` | Produk, lot stok, buku besar stok, susut, stok opname, perintah `check_mass_balance` |
| `pos/` | Kasir, pesanan, struk, shift dan laci kas |
| `invoicing/` | Pembeli, invoice, pembayaran, rekening pembayaran |
| `reports/` | Analitik dan penelusuran |
| `geo/` | Poligon peta, cuaca, data satelit |
| `templates/` | Template halaman |
| `locale/` | Terjemahan bahasa Inggris |

Aturan bisnis ada di `services.py` setiap app; view dibuat tipis.

### Mulai cepat

Dengan Python 3.12+ terpasang, klik dua kali `Start-GoTani.bat` (Windows) atau jalankan `./start.sh` (macOS / Linux): semua dipasang otomatis, lalu diminta memilih data demo atau mulai bersih, dan browser terbuka. Atau secara manual:

```powershell
py -3.12 -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
python manage.py migrate
python manage.py createcachetable
python manage.py createsuperuser
python manage.py runserver
```

Buka http://127.0.0.1:8000 dan masuk dengan akun yang baru dibuat. Untuk mencoba aplikasi dengan data demo 90 hari, jalankan `python manage.py seed_demo --only ATP` sebagai ganti `createsuperuser` lalu masuk sebagai `owner` / `gotani-demo-2026`. Langkah lengkap, penyiapan awal dan pemecahan masalah: [RUN_LOCALLY.md](RUN_LOCALLY.md).

### Pengujian

```powershell
python manage.py test
python manage.py check_mass_balance
```

Dua uji konkurensi (dua pembeli berebut kg terakhir) butuh PostgreSQL dan dilewati di SQLite. Semua layanan web eksternal di-mock saat pengujian.

### Lisensi

MIT. Lihat [LICENSE](LICENSE).
