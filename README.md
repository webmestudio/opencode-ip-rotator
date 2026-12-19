# OpenCode IP Rotator & Proxy Server

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg?style=flat-square)](https://opensource.org/licenses/MIT)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-brightgreen.svg?style=flat-square&logo=python)](https://python.org)

Server proxy lokal yang ringan untuk memakai **model gratis OpenCode** dari aplikasi apa pun yang kompatibel dengan OpenAI/Anthropic — termasuk OpenCode, VS Code (Cline, Roo Code, Continue), Cursor, atau SDK biasa.

Proxy ini mengurus semua syarat teknis yang diminta upstream OpenCode (header sesi, TLS, format request), mendeteksi model gratis secara otomatis, mendukung streaming, dan **merotasi IP publik** lewat Cloudflare WARP atau daftar proxy sendiri.

---

## Daftar Isi

- [Fitur Utama](#fitur-utama)
- [Kebutuhan Perangkat Lunak](#kebutuhan-perangkat-lunak)
- [Struktur Proyek](#struktur-proyek)
- [Cara Menjalankan](#cara-menjalankan)
- [Konfigurasi Klien](#konfigurasi-klien)
- [Dashboard](#dashboard)
- [Proxy Pool Keluar](#proxy-pool-keluar)
- [Daftar Endpoint](#daftar-endpoint)
- [Variabel Environment](#variabel-environment)
- [Testing](#testing)
- [Tips & Pemecahan Masalah](#tips--pemecahan-masalah)
- [Lisensi](#lisensi)

---

## Fitur Utama

- **Kompatibel OpenAI & Anthropic** — menyediakan `/v1/chat/completions`, `/v1/responses`, `/v1/messages`, dan `/v1/models`. Bisa dipakai OpenCode, Cline, Roo Code, Continue, Cursor, atau SDK OpenAI/Anthropic.
- **Kompatibel protokol & TLS** — menyuntikkan header sesi OpenCode yang dibutuhkan dan menyesuaikan cipher TLS agar lolos gateway Cloudflare di sisi upstream.
- **Deteksi model otomatis** — secara berkala mengambil katalog OpenCode dan menampilkan semua model gratis (termasuk `big-pickle`) tanpa konfigurasi manual.
- **Rotasi IP otomatis saat kena limit** — begitu upstream membalas HTTP 429 / `FreeUsageLimitError`, proxy merotasi IP publik lewat WARP lalu mencoba ulang sekali. Dibatasi cooldown (`ROTATE_ON_429_COOLDOWN`, default 120 detik) supaya tidak terjadi disconnect/reconnect berulang.
- **Rotasi IP berkala** — IP diganti tiap `WARP_ROTATION_INTERVAL` detik (default 300 detik / 5 menit). Bisa dimatikan dengan nilai `0`.
- **Aman untuk streaming** — stream yang sedang berjalan tidak diputus oleh rotasi; rotasi menunggu stream selesai.
- **Proxy pool sendiri** — kalau punya proxy residential/datacenter, isi lewat dashboard, API, atau file `data/proxies.txt`. Request dirotasi bergiliran (round-robin).
- **Dashboard real-time** — antarmuka web di `/dashboard` yang memperbarui data otomatis tiap detik (tanpa refresh), lengkap dengan pemakaian token per model, IP publik aktif, jumlah rotasi, riwayat IP (SQLite), manajemen proxy, dan panduan koneksi editor.
- **Info koneksi editor** — URL, API key, dan model yang perlu diisi ditampilkan di console saat server start dan di panel **Connect an editor** pada dashboard.

---

## Kebutuhan Perangkat Lunak

### Wajib

| Komponen | Keterangan |
| :--- | :--- |
| **Python 3.10+** | Untuk menjalankan server secara native (`start.bat`, `main.py`, atau `server.py`). Saat instalasi, centang **"Add python.exe to PATH"**. |
| **Koneksi internet** | Diperlukan untuk mengakses `opencode.ai` (model & katalog) dan mengunduh dependensi saat pertama kali dijalankan. |
| **Port 8000** | Port default proxy + dashboard. Bisa diganti lewat `PORT` (misalnya `8080`) bila bentrok. |

### Opsional (sesuai metode yang dipakai)

| Komponen | Dibutuhkan untuk | Keterangan |
| :--- | :--- | :--- |
| **Cloudflare WARP** + `warp-cli` | Rotasi IP native di Windows | Unduh dari situs resmi Cloudflare. `start.bat` akan meminta hak Administrator karena `warp-cli` membutuhkannya. Tidak wajib kalau memakai proxy sendiri. |
| **Docker + Docker Compose** | Metode Docker | Docker v20+ dan Compose v2. Container `warp-rotator` membutuhkan `/dev/net/tun` dan mode privileged (sudah disiapkan di `docker-compose.yml`). |
| **`uv`** | Metode `uv run --no-project main.py` | Pengganti `pip` + virtualenv. Instalasi: <https://astral.sh/uv>. |
| **Git** | Clone repo / update | Tidak wajib kalau folder proyek sudah ada. |
| **Browser modern** | Dashboard | Chrome, Edge, Firefox, atau Safari versi terbaru (mendukung EventSource/SSE untuk update real-time). |
| **Proxy residential/datacenter** | Alternatif WARP | Format `http`, `https`, `socks4`, `socks4a`, `socks5`, `socks5h`. Diisi lewat panel Proxy pool atau `data/proxies.txt`. |

### Sistem Operasi

- **Windows 10/11** — paling mudah lewat `start.bat` (klik dua kali).
- **Linux/macOS** — jalankan dengan `uv run --no-project main.py`, `python server.py`, atau Docker. Rotasi WARP native mengikuti dukungan `warp-cli` di OS tersebut; Docker adalah pilihan paling konsisten.
- **Docker** — Python dan WARP tidak perlu dipasang di host karena berjalan di dalam container.

### Dependensi Python (terpasang otomatis)

Daftar paket ada di `requirements.txt`:

| Paket | Fungsi |
| :--- | :--- |
| `fastapi` + `uvicorn[standard]` | Server HTTP dan endpoint API |
| `pydantic` v2 | Validasi request/response |
| `curl_cffi` | Request ke upstream dengan impersonasi TLS |
| `jinja2` | Render halaman dashboard |
| `prometheus-client` | Metrik Prometheus |

`start.bat` dan metode manual memasang paket ini otomatis. Pada metode `uv`, dependensi dibaca dari deklarasi inline di `main.py`.

---

## Struktur Proyek

```
opencode-ip-rotator/
├── start.bat                    # Peluncur Windows (klik dua kali)
├── main.py                      # Satu perintah untuk menjalankan semuanya
├── server.py                    # Aplikasi FastAPI (proxy)
├── rotator.py                   # Layanan rotasi IP Cloudflare WARP
├── core/
│   ├── config.py                # Konfigurasi & timeout
│   ├── db.py                    # Penyimpanan SQLite (riwayat IP & pemakaian token)
│   └── metrics.py               # Metrik in-memory & Prometheus
├── routes/
│   ├── chat.py                  # /v1/chat/completions, /v1/messages, /v1/responses
│   ├── models.py                # /v1/models
│   ├── proxies.py               # CRUD + import proxy pool
│   └── system.py                # /health, /status, /metrics, /dashboard (termasuk live stream)
├── services/
│   ├── discovery.py             # Deteksi model gratis OpenCode
│   ├── proxy_pool.py            # Rotasi proxy outbound (round-robin) + CRUD
│   └── upstream.py              # Transport ke OpenCode (TLS, header, streaming)
├── templates/
│   └── dashboard.html           # Tampilan dashboard
├── data/
│   ├── metrics.db               # Database SQLite (riwayat IP + pemakaian model)
│   └── proxies.txt              # Daftar proxy kelolaan (dibuat otomatis)
├── docker-compose.yml           # Deployment Docker (proxy + warp-rotator)
├── requirements.txt
└── tests/                       # Test otomatis
```

---

## Cara Menjalankan

### Metode 1 — Windows sekali klik (`start.bat`)

Klik dua kali file `start.bat` di folder proyek. Yang terjadi:

1. **Pertama kali saja:** membuat `.venv` dan memasang dependensi (butuh internet).
2. Muncul dialog **UAC** → klik **Yes** (wajib Administrator karena `warp-cli` butuh hak admin untuk rotasi).
3. Server proxy, rotator WARP, dan pemantau limit berjalan.
4. Browser terbuka otomatis **satu kali** ke `http://localhost:8000/dashboard`.

Catatan:

- Kalau server sudah berjalan, `start.bat` hanya membuka dashboard lalu selesai.
- Hentikan server dengan `Ctrl+C` di jendela console atau tutup jendelanya.
- Syarat: **Python 3.10+** dari [python.org](https://www.python.org/downloads/) dengan opsi *"Add python.exe to PATH"* dicentang.
- Rotasi IP lewat WARP butuh **Cloudflare WARP** terpasang di Windows. Kalau tidak mau memasang WARP, gunakan proxy sendiri di [Proxy Pool Keluar](#proxy-pool-keluar).
- `warp-cli` dijalankan dalam **mode proxy** (SOCKS lokal di `127.0.0.1:40000`), jadi hanya trafik proxy yang lewat WARP — koneksi internet lain di komputer tetap normal.

Variabel opsional sebelum menjalankan `start.bat`:

| Variabel | Fungsi |
| :--- | :--- |
| `PORT` | Port server proxy (default `8000`) |
| `ROTATOR_NO_BROWSER=1` | Jangan buka dashboard otomatis di browser |
| `ROTATOR_SKIP_ELEVATE=1` | Jangan minta hak Administrator |

Contoh di CMD:

```bat
set PORT=8080
set ROTATOR_NO_BROWSER=1
start.bat
```

### Metode 2 — Docker (disarankan untuk server)

1. Jalankan container:
   ```bash
   docker compose up -d --build
   ```
2. Buka dashboard: `http://localhost:8000/dashboard`
3. Hentikan:
   ```bash
   docker compose down
   ```

Docker menjalankan **dua container**:

- `proxy-server` → port `8000` (proxy + dashboard)
- `warp-rotator` → port `8001` (rotasi IP WARP)

Keduanya berbagi folder `./data` (database `metrics.db` dan `proxies.txt`). Container `warp-rotator` membutuhkan `/dev/net/tun` dan mode privileged — sudah disiapkan di `docker-compose.yml`.

### Metode 3 — Satu perintah dengan `uv`

Cara tercepat menjalankan semuanya (proxy + rotator WARP + pemantau limit):

```bash
uv run --no-project main.py
```

`main.py` mandiri — dependensi ditulis langsung di dalam file, jadi tidak perlu `pip install` atau mengaktifkan virtualenv. Yang berjalan:

- Server proxy FastAPI di `http://127.0.0.1:8000`
- Rotator IP Cloudflare WARP (cek kesehatan, rotasi berkala, endpoint rotate di port `8001`)
- Pemantau limit gratis OpenCode yang mencatat kejadian 429. Rotasi tetap dilakukan sekali di jalur request 429 (dibatasi `ROTATE_ON_429_COOLDOWN`), sehingga satu limit tidak memicu dua kali disconnect/reconnect.

Buka dashboard di `http://localhost:8000/dashboard`, hentikan dengan `Ctrl+C`. Di Windows, jalankan dari terminal **Administrator** agar `warp-cli` bisa merotasi.

### Metode 4 — Manual (dua proses)

1. Pasang dependensi:
   ```bash
   pip install -r requirements.txt
   ```
2. Jalankan server proxy:
   ```bash
   python server.py
   ```
3. (Opsional) Jalankan rotator WARP di terminal lain, kalau `warp-cli` terpasang:
   ```bash
   python rotator.py
   ```

---

## Konfigurasi Klien

Proxy ini kompatibel dengan format **OpenAI** dan **Anthropic**, jadi bisa dipakai OpenCode, VS Code (Cline, Roo Code, Continue), Cursor, atau SDK OpenAI/Anthropic biasa.

### 1. Tiga pengaturan yang diperlukan

| Pengaturan | Nilai | Keterangan |
| :--- | :--- | :--- |
| **Base URL** | `http://127.0.0.1:8000/v1` | Ganti `127.0.0.1` dengan IP LAN kalau akses dari perangkat lain |
| **API key** | `sk-local` (bebas) | Nilai apa saja, yang penting tidak kosong. Proxy menyuntikkan autentikasi free-tier ke upstream sendiri. |
| **Model** | `big-pickle` | Lihat daftar lengkap di `http://127.0.0.1:8000/v1/models` |

> **Tip:** Semua nilai ini juga sudah ditampilkan di panel **Connect an editor** pada dashboard (`/dashboard`) dan dicetak di console saat server start.

---

### 2. OpenCode (`~/.config/opencode/opencode.jsonc`)

**Schema terbaru (`providers`) — direkomendasikan:**

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "providers": {
    "opencode-ip-rotator": {
      "name": "OpenCode IP Rotator",
      "package": "@opencode/ai/providers/openai-compatible",
      "settings": {
        "baseURL": "http://127.0.0.1:8000/v1"
      },
      "models": {
        "big-pickle": {
          "name": "Big Pickle"
        }
      }
    }
  }
}
```

**Schema lama (`provider`) — untuk OpenCode versi lama:**

```jsonc
{
  "provider": {
    "opencode-ip-rotator": {
      "npm": "@ai-sdk/openai-compatible",
      "options": {
        "baseURL": "http://127.0.0.1:8000/v1",
        "apiKey": "any"
      },
      "name": "OpenCode IP Rotator"
    }
  }
}
```

**Sebagai provider Anthropic (OpenCode):**

```jsonc
{
  "provider": {
    "my-anthropic-proxy": {
      "npm": "@ai-sdk/anthropic",
      "options": {
        "baseURL": "http://127.0.0.1:8000",
        "apiKey": "any"
      }
    }
  }
}
```

---

### 3. VS Code — Cline / Roo Code

1. Buka **Settings → API Provider → OpenAI Compatible**.
2. Isi **Base URL**: `http://127.0.0.1:8000/v1`
3. Isi **API Key**: `sk-local`
4. Isi **Model ID**: `big-pickle` (atau pilih dari `/v1/models`)
5. Di opsi lanjutan: context window `200000`, max output `32000`.

---

### 4. VS Code — Continue

Tambahkan ke `config.json`:

```json
{
  "models": [
    {
      "title": "OpenCode Free",
      "provider": "openai",
      "model": "big-pickle",
      "apiBase": "http://127.0.0.1:8000/v1",
      "apiKey": "sk-local"
    }
  ]
}
```

---

### 5. OpenAI SDK (Python)

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8000/v1", api_key="sk-local")

reply = client.chat.completions.create(
    model="big-pickle",
    messages=[{"role": "user", "content": "halo"}],
)
print(reply.choices[0].message.content)
```

---

### 6. Klien Anthropic-compatible

Gunakan base URL **tanpa** `/v1`:

```
http://127.0.0.1:8000
```

Klien akan secara otomatis memanggil `/v1/messages`. API key bebas (misalnya `sk-local`).

---

### 7. Akses dari perangkat lain (LAN)

Kalau membuka proxy dari perangkat lain di jaringan yang sama, ganti `127.0.0.1` dengan **IP LAN komputer ini** (misalnya `http://192.168.1.10:8000/v1`). Semua trafik tetap melewati rotasi IP proxy.

---

## Dashboard

Buka `http://localhost:8000/dashboard` (atau `http://127.0.0.1:8000/dashboard`).

**Isi dashboard:**

- **Ringkasan** — IP publik terverifikasi + lokasi, total request, request sukses, jumlah respons 429, jumlah rotasi WARP, dan uptime.
- **Model usage** — jumlah request dan total token per model (dicatat saat request/stream selesai).
- **Recent IP changes** — 10 riwayat perubahan IP terakhir, diambil dari database SQLite.
- **Connect an editor** — base URL, API key, model, tombol Copy, dan panduan Cline/Roo Code, Continue, OpenAI SDK, serta klien Anthropic.
- **Proxy pool** — tambah, edit, hapus, dan import proxy massal.

**Update real-time:**

- Dashboard memakai **Server-Sent Events** (`/dashboard/events`) yang mengirim data tiap **1 detik** — jadi angka IP, request, 429, rotasi, dan pemakaian token berubah sendiri tanpa refresh.
- Kalau SSE tidak tersedia/terblokir, dashboard otomatis kembali ke polling tiap **5 detik**.
- Setelah memperbarui kode, **restart server** lalu lakukan **hard refresh** (`Ctrl+F5`) sekali agar JavaScript baru termuat.
- Jumlah rotasi (WARP rotations) adalah hitungan sejak server start (reset saat restart). Riwayat IP dan pemakaian token tersimpan di `data/metrics.db` sehingga tidak hilang saat restart.

---

## Proxy Pool Keluar

Kalau punya proxy residential atau datacenter, request ke upstream OpenCode bisa diarahkan lewat proxy tersebut (bergiliran / round-robin).

### Lewat Dashboard

Buka `/dashboard` → panel **Proxy pool**:

- **Tambah** proxy (`http://`, `https://`, `socks4`, `socks4a`, `socks5`, `socks5h`).
- **Edit** atau **Hapus** entri yang ada.
- **Import massal** — tempel teks atau pilih file `.txt` (satu proxy per baris; baris kosong dan komentar `#` diabaikan; duplikat dan entri tidak valid dilaporkan otomatis).

Perubahan langsung disimpan secara atomik ke `data/proxies.txt` dan pool rotasi langsung dimuat ulang. Komentar dan baris kosong di file dipertahankan.

### REST API

| Endpoint | Method | Deskripsi |
| :--- | :--- | :--- |
| `/proxies` | `GET` | Daftar proxy kelolaan, jumlah dari env, dan ukuran pool rotasi |
| `/proxies` | `POST` | Tambah satu proxy: `{"proxy": "http://host:8080"}` |
| `/proxies/import` | `POST` | Import massal: `{"text": "baris1\nbaris2"}` atau `{"proxies": ["...", "..."]}` |
| `/proxies/{index}` | `PUT` | Ubah proxy di indeks (mulai 0): `{"proxy": "socks5://host:1080"}` |
| `/proxies/{index}` | `DELETE` | Hapus proxy di indeks (mulai 0) |

### Python API

```python
from services import proxy_pool

proxy_pool.list_managed_proxies()
proxy_pool.add_proxy("http://user:pass@proxy1.example.com:8080")
proxy_pool.update_proxy(0, "socks5://proxy2.example.com:1080")
proxy_pool.delete_proxy(0)
proxy_pool.import_proxies(text="http://proxy3:8080\nsocks5://proxy4:1080")
```

### Variabel `PROXY_LIST`

Selain file, proxy juga bisa diberikan lewat environment variable `PROXY_LIST` (dipisah koma). Entri ini ikut masuk pool rotasi, tetapi **read-only** di UI/API:

```bash
PROXY_LIST="http://proxy1:8080,socks5://proxy2:1080" docker compose up -d
```

---

## Daftar Endpoint

| Endpoint | Method | Deskripsi |
| :--- | :--- | :--- |
| `/v1/chat/completions` | `POST` | Chat completion kompatibel OpenAI (streaming & non-streaming) |
| `/v1/responses` | `POST` | Endpoint Responses API (kompatibel OpenAI) |
| `/v1/messages` | `POST` | Chat completion kompatibel Anthropic |
| `/v1/models` | `GET` | Daftar model gratis aktif beserta metadata lengkap dari katalog OpenCode |
| `/dashboard` | `GET` | Dashboard web (metrik + manajemen proxy + info editor) |
| `/dashboard/stats` | `GET` | Snapshot statistik dashboard dalam format JSON |
| `/dashboard/events` | `GET` | Stream Server-Sent Events untuk update dashboard real-time |
| `/discovery` | `GET` | Info koneksi untuk setup otomatis klien (base_url, api_key, model, dashboard_url) |
| `/proxies` | `GET` / `POST` | Lihat daftar proxy / tambah satu proxy |
| `/proxies/import` | `POST` | Import proxy massal |
| `/proxies/{index}` | `PUT` / `DELETE` | Ubah / hapus proxy kelolaan berdasarkan indeks |
| `/metrics` | `GET` | IP publik, metrik token, dan statistik operasional (JSON) |
| `/health` | `GET` | Cek kesehatan server |
| `/status` | `GET` | Alias `/health` |

Port `8001` (khusus rotator WARP, internal): `GET /health`, `GET /status`, `POST /rotate`.

---

## Variabel Environment

### Umum

| Variabel | Default | Deskripsi |
| :--- | :--- | :--- |
| `PORT` | `8000` | Port server proxy |
| `DEFAULT_MODEL` | `big-pickle` | Model cadangan kalau klien tidak menyebutkan model |
| `MODEL_DISCOVERY_INTERVAL` | `300` | Interval (detik) memperbarui daftar model gratis |
| `STREAM_TIMEOUT` | `600` | Batas waktu total request streaming ke upstream (detik) |
| `PROXY_LIST_FILE` | `data/proxies.txt` | Lokasi file daftar proxy kelolaan |
| `PROXY_LIST` | `""` | Daftar proxy dipisah koma (read-only di UI) |
| `CUSTOM_OUTBOUND_PROXY` | `""` | Satu proxy statis untuk semua request keluar |
| `METRICS_DB_PATH` | `data/metrics.db` | Lokasi database SQLite |
| `CORS_ALLOW_ORIGINS` | `""` | Daftar origin yang diizinkan (dipisah koma); kosong = tidak ada akses lintas-origin |

### Rotasi IP & WARP

| Variabel | Default | Deskripsi |
| :--- | :--- | :--- |
| `ROTATE_ON_429` | `1` | Rotasi IP lalu coba ulang sekali saat upstream membalas 429 (`0` = nonaktif) |
| `ROTATE_ON_429_COOLDOWN` | `120` | Jeda minimum (detik) antar-rotasi yang dipicu 429 |
| `WARP_ROTATION_INTERVAL` | `300` | Interval rotasi berkala (detik); `0` = matikan rotasi berkala |
| `WARP_CHECK_ENDPOINT` | `https://opencode.ai` | Endpoint yang dicek rotator untuk mendeteksi 429 |
| `WARP_CHECK_INTERVAL` | `15` | Interval cek kesehatan (detik) |
| `WARP_PROXY_PORT` | `40000` | Port SOCKS lokal WARP (mode proxy) |
| `WARP_ROTATOR_URL` | `http://warp-rotator:8001` | URL layanan rotator (Docker); saat native otomatis fallback ke `127.0.0.1:8001` |
| `ROTATOR_TOKEN` | `""` | Kalau diisi, endpoint `/rotate` di port 8001 wajib menyertakan header `X-Rotator-Token` |

### Dashboard

| Variabel | Default | Deskripsi |
| :--- | :--- | :--- |
| `DASHBOARD_STREAM_INTERVAL` | `1` | Jeda antar-frame SSE di `/dashboard/events` (detik, minimal `0.25`) |
| `DASHBOARD_IP_CACHE_TTL` | `15` | Lama cache lookup IP/lokasi (detik); otomatis dibuang saat rotasi menghasilkan IP baru |

---

## Testing

Jalankan semua test (tanpa perlu `pytest`, cukup pustaka standar Python):

```bash
python -m unittest discover -s tests -v
```

Atau di Windows dengan virtualenv proyek:

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Uji asap (smoke test) ke instance yang sedang berjalan:

```bash
python test.py
```

Catatan: `tests/test_server_routes.py` membutuhkan paket `httpx2` (untuk `TestClient` Starlette). Tanpa paket itu, hanya file test tersebut yang error; test lain tetap berjalan normal.

---

## Tips & Pemecahan Masalah

- **Port 8000 sudah terpakai** → jalankan dengan port lain, misalnya `set PORT=8080` lalu `start.bat`.
- **Kena limit 429 terus** → IP WARP bersifat publik bersama dan bisa saja sudah terpakai orang lain. Coba isi proxy yang lebih "segar" di panel Proxy pool, atau tunggu reset harian OpenCode (00:00 UTC / 07:00 WIB).
- **Cloudflare WARP tidak ditemukan** → pasang dari situs resmi Cloudflare, atau gunakan proxy sendiri di `data/proxies.txt`.
- **`warp-cli` gagal / minta admin** → pastikan server dijalankan sebagai Administrator.
- **Perubahan kode tidak berefek** → server berjalan tanpa auto-reload; hentikan lalu jalankan ulang. Untuk dashboard, lakukan `Ctrl+F5` setelah restart.
- **Dashboard tidak update sendiri** → pastikan server sudah versi terbaru (endpoint `/dashboard/events` ada). Kalau SSE terblokir, dashboard tetap polling tiap 5 detik.
- **Data usage kosong padahal ada request** → pemakaian dicatat setelah request/stream selesai; pastikan server memakai versi terbaru.

---

## Lisensi

Proyek ini dirilis di bawah [MIT License](LICENSE).
