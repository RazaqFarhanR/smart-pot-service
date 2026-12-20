# Smart Pot Service

Backend FastAPI untuk menerima telemetri MQTT dari perangkat ESP32-S3, menjalankan inferensi Cloud, mengelola sesi benchmark (**Replay** & **Quick Snapshot**), serta menyediakan API dan ekspor CSV untuk dashboard web.

## Struktur Proyek

```text
smart-pot-service/
├── main.py                  # Entrypoint FastAPI (lifespan, middleware, router)
├── setup_admin.py           # CLI penyiapan kredensial admin (Argon2id)
├── board_registry.json      # Registri papan aktif (SMARTPOT-EDGE-01, SMARTPOT-CLOUD-01)
├── schema.sql               # Skema SQLite tunggal (tables & views)
├── core/                    # Infrastruktur inti (auth, config, database, model, mqtt)
├── features/                # Modul per fitur (health, devices, telemetry, sessions, predictions)
└── tests/                   # Unit test inti & integration/ (broker MQTT opt-in)
```

## Mulai Cepat

```powershell
# 1. Buat virtual environment & pasang dependensi
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 2. Siapkan konfigurasi & akun admin
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
.\.venv\Scripts\python.exe setup_admin.py

# 3. Jalankan layanan (gunakan --workers 1)
.\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8090 --reload
```

## Pengujian

```powershell
.\.venv\Scripts\python.exe -m pytest -q -rs
```

Tes integrasi broker di `tests/integration/` dilewati secara bawaan kecuali `RUN_MQTT_INTEGRATION=1` (memerlukan paket `amqtt==0.12.2`) atau `TEST_MQTT_PORT` disetel ke broker Mosquitto uji.

## Konfigurasi Utama (`.env` / `.env.local`)

| Variabel | Keterangan |
| :--- | :--- |
| `HOST`, `PORT`, `RELOAD`, `DEVELOPMENT` | Konfigurasi server (`DEVELOPMENT=true` mengaktifkan `/docs` & `/api/v1/predict`) |
| `CORS_ORIGINS` | Array JSON origin dashboard yang diizinkan |
| `DATABASE_PATH` | Lokasi SQLite (default: `../data/smart_pot_candidate_v1.sqlite3`) |
| `MODEL_PATH` | Lokasi artefak model `.joblib` (relatif terhadap root layanan atau absolut) |
| `MQTT_ENABLED`, `MQTT_HOST`, `MQTT_PORT` | Aktivasi dan alamat broker Mosquitto |
| `MQTT_USERNAME`, `MQTT_PASSWORD`, `MQTT_TLS`, `MQTT_CA_FILE` | Autentikasi & TLS broker |
| `ADMIN_USERNAME`, `ADMIN_PASSWORD_HASH` | Kredensial admin Argon2id (diatur via `setup_admin.py` di `.env.local`) |

## Endpoint API

| Method | Endpoint | Keterangan |
| :--- | :--- | :--- |
| `GET` | `/health` | Status proses HTTP (publik) |
| `GET` | `/ready` | Kesiapan database & langganan MQTT |
| `POST` | `/api/v1/auth/login` | Login admin (cookie sesi `smartpot_session`, 8 jam, in-memory) |
| `GET` | `/api/v1/auth/me` | Informasi sesi aktif |
| `POST` | `/api/v1/auth/logout` | Logout & pencabutan sesi |
| `GET` | `/api/v1/devices` | Daftar papan aktif |
| `GET` | `/api/v1/devices/{board_id}/latest` | Pembacaan terbaru per papan |
| `GET` | `/api/v1/devices/{board_id}/telemetry` | Riwayat telemetri per papan (`start`, `end`, `limit`) |
| `GET` | `/api/v1/devices/{board_id}/diagnostics` | Diagnostik & inferensi terakhir per papan |
| `GET` | `/api/v1/devices/{board_id}/events` | Daftar event perangkat |
| `GET` | `/api/v1/telemetry` | Tabel telemetri berpaginasi (snapshot) |
| `GET` | `/api/v1/telemetry.csv` | Ekspor CSV telemetri operasional |
| `POST` | `/api/v1/sessions` | Buat sesi baru (`replay` / `quick_snapshot`, `network_type: "lan"`) |
| `GET` | `/api/v1/sessions` | Daftar sesi |
| `GET` | `/api/v1/sessions/{run_id}` | Detail & progres sesi |
| `POST` | `/api/v1/sessions/{run_id}/stop` | Hentikan sesi aktif |
| `GET` | `/api/v1/sessions/{run_id}/export/{export_format}` | Ekspor `{run_id}_{format}_v1.csv` atau `{run_id}_manifest.json` |
| `POST` | `/api/v1/predict` | Prediksi langsung 9 fitur *(hanya saat `DEVELOPMENT=true`)* |

> Seluruh endpoint selain `/health` dan `/api/v1/auth/login` memerlukan cookie sesi login; semua permintaan `POST` memvalidasi header `Origin`.

## Topik MQTT

| Arah / Fungsi | Topik |
| :--- | :--- |
| Telemetri perangkat | `smart_pot/{edge\|cloud}/telemetry` |
| Status perangkat | `smart_pot/{edge\|cloud}/status` |
| Inferensi Cloud | `smart_pot/cloud/infer/request` & `smart_pot/cloud/infer/response` |
| Sesi pengujian | `smart_pot/sessions/{device_id}/{command\|ack\|event}` |

## Catatan Operasional

- **Single worker wajib** (`--workers 1`) karena sesi login disimpan di memori dan layanan mengelola satu koneksi konsumen MQTT.
- **Skema database:** tabel dan `VIEW` dibuat otomatis dari `schema.sql` pada file SQLite kosong. Jika `schema.sql` berubah, gunakan file database baru (startup menolak skema yang tidak cocok).
- **Replay dua papan:** satu `run_id`, dieksekusi berurutan **Edge → Cloud** setelah indeks unik `0–191` dan `done` Edge diterima.
- **Keamanan produksi:** aktifkan `DEVELOPMENT=false`, gunakan HTTPS + reverse proxy, autentikasi/ACL Mosquitto dengan TLS, serta simpan `.env` / `.env.local` di luar Git.
