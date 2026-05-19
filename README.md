# Polygon Komplek Analyzer 🗺️

Sistem penganalisis dan pengecekan coverage area / komplek pelanggan Nusanet yang terintegrasi secara dinamis dengan Google My Maps, PostgreSQL lokal, dan database MariaDB pusat (`db.mdn.nusa.net.id`).

## Fitur Utama ✨
1. **Dynamic Google My Maps Sync**: Sinkronisasi batas wilayah komplek (poligon) secara otomatis dari URL/ID Google My Maps langsung ke database lokal.
2. **Dual-Path Spasial Engine**: Deteksi PostGIS otomatis. Jika PostGIS tidak tersedia di database PostgreSQL lokal Anda, sistem akan secara otomatis beralih ke engine ray-casting spasial bawaan Python secara mulus.
3. **Pencarian Real-Time**: Integrasi langsung dengan MariaDB `db.mdn.nusa.net.id` untuk membandingkan koordinat GPS pelanggan dan memplot lokasinya secara interaktif.
4. **Custom Premium Web UI**: Antarmuka berbasis web modern (gelap/dark mode), responsif, menggunakan Leaflet Maps, autocomplete pencarian komplek, dan panel Polygon Editor yang mutakhir.
5. **CLI Utility Tool**: Utilitas CLI canggih untuk pengecekan cepat langsung dari terminal.
6. **Robust Security (.env)**: Seluruh konfigurasi dan kredensial sensitif dipisahkan dengan aman ke dalam file `.env`.

---

## Prasyarat & Instalasi 🚀

1. Klon repositori ini:
   ```bash
   git clone https://github.com/tomiperdana49/polygon-komplek-analyzer.git
   cd polygon-komplek-analyzer
   ```

2. Buat Virtual Environment Python dan pasang dependensi:
   ```bash
   python3 -m venv venv
   source venv/bin/activate
   pip install -r requirements.txt
   ```

3. Konfigurasi kredensial Anda di dalam berkas `.env`:
   ```env
   # MySQL Configuration (Nusanet db.mdn.nusa.net.id)
   MYSQL_HOST=db.mdn.nusa.net.id
   MYSQL_USER=ro_cdr
   MYSQL_PASSWORD=your_password
   MYSQL_DB=Nusanet
   MYSQL_PORT=3306

   # PostgreSQL Configuration (Local coverage_system)
   PG_HOST=localhost
   PG_USER=bagundal
   PG_PASSWORD=BagundalAjo
   PG_DB=coverage_system
   PG_PORT=5432

   # Google My Maps Default Map ID
   GOOGLE_MYMAPS_MID=1cO41Yt3s5DGm9iT8UCFyNPPawDAb-Y0
   ```

---

## Cara Menjalankan 💡

### 1. Menjalankan Web Dashboard
```bash
./venv/bin/python3 app.py
```
Akses melalui peramban web di alamat: **[http://localhost:5050](http://localhost:5050)**

### 2. Menggunakan CLI Tool (Terminal)
Untuk mencari pelanggan di dalam/di luar cakupan:
```bash
./venv/bin/python3 check-poligon-komplek.py "[Nama Komplek]" [status: inside/outside/all]
```
Contoh:
```bash
./venv/bin/python3 check-poligon-komplek.py "Grand Cemara asri" outside
```

### 3. Sinkronisasi Mandiri CLI
Untuk memperbarui data poligon lokal langsung dari Google My Maps:
```bash
./venv/bin/python3 import_mymaps.py
```

---

*Dikembangkan oleh Tim Nusanet & Antigravity (Google DeepMind Team).*
