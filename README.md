# Perangkat lunak potensiostat LecSens CV

Firmware ESP32-C3 dan GUI lokal untuk voltametri siklik. Data dikirim lewat kabel USB-C modul ESP32-C3. GUI ini menggantikan `lc.py` (program LecSens sebelumnya), yang hanya bisa dipakai dengan Rodeostat.

| File | Isi |
|---|---|
| `firmware/lecsens_cv_esp32c3/lecsens_cv_esp32c3.ino` | Membangkitkan gelombang CV di DAC8551, membaca arus dan potensial RE dari ADS1115, dan mengatur saklar CE |
| `gui/lecsens_gui.py` | Tampilan: koneksi, isian sampel, parameter CV, grafik I terhadap E per scan |
| `gui/lecsens_inti.py` | Protokol serial, konversi arus dan potensial, simulator, simpan CSV dan Excel |
| `gui/konfigurasi.json` | RF, ukuran LSB, arah tanda, koreksi nol arus, parameter bawaan |
| `gui/requirements.txt` | Pustaka Python |

## 1. Unggah firmware

1. Arduino IDE, Boards Manager: core **esp32 by Espressif**.
2. Board: **Nologo ESP32C3 Super Mini**. USB CDC On Boot sudah Enabled di board ini.
3. Buka `lecsens_cv_esp32c3.ino`, lalu Upload. Tidak butuh pustaka tambahan.

Uji di Serial Monitor 115200 dengan Newline:

| Ketik | Tanda berhasil |
|---|---|
| `HELLO` | `OK LECSENS 1.0 ADS=ADA` |
| `KAL` | `OK KAL 62.5xx -25xxxxx`. Angka pertama harus dekat 62,5 uV per kode |
| `READ` | `R,<arus>,<RE>,<DAC>`, tiga angka mentah ADS |

## 2. Jalankan GUI

```bash
pip install -r requirements.txt
python lecsens_gui.py
```

Pilih port `/dev/cu.usbmodem…` atau **SIMULASI (tanpa alat)**, lalu klik **Hubungkan**.

Parameter sama dengan `lc.py`: E vertex 1, E vertex 2, scan rate, dan jumlah scan. Ada tambahan waktu diam di E1 dan laju sampel. Nilai bawaannya sama dengan `lc.py`: −1,0 V, 1,0 V, 0,2 V/s, 1 scan, diam 1 s, 100 Hz. Scan bergerak dari E1 ke E2 lalu kembali ke E1.

Setiap scan selesai atau dihentikan, dua file tersimpan otomatis di folder `data/`:

| File | Isi |
|---|---|
| `<sampel>_U<ulangan>_<tanggal_jam>.xlsx` | Format sama dengan `lc.py`: lembar `Data CV`, pasangan kolom V dan µA per scan, E dibulatkan 0,01 V dan arus dirata-rata per langkah, grafik scatter |
| `<sampel>_U<ulangan>_<tanggal_jam>.csv` | Semua titik mentah: waktu, fase, scan, E setpoint, E terukur di RE, arus, dan nilai mentah ADS. Baris `#` berisi parameter. Baca dengan `pd.read_csv(path, comment="#")` |

Kolom tegangan di Excel adalah E setpoint, sama dengan data Rodeostat. Tombol **Simpan Excel sebagai** memakai sumbu yang dipilih di panel Tampilan, sehingga bisa juga menyimpan E terukur.

## Cara kerja firmware

- Potensial sel didefinisikan sebagai E = DAC_OUT − VMID. Saat menyala, CE terputus dan DAC 0 V.
- Tiap awal scan, firmware memutus CE, menulis dua kode DAC, dan mengukur DAC_OUT − VMID lewat ADS. Hasilnya dipakai untuk mengubah E menjadi kode DAC. Jadi selisih kecil VREF atau VMID dari nilai nominal tidak menggeser potensial.
- DAC diperbarui tiap 1 ms supaya tangga potensial halus. Pada 0,2 V/s, langkahnya 0,2 mV.
- Tiap sampel, ADS membaca dua kanal pada 475 SPS dengan rentang ±2,048 V: arus dari A0 − A3 dan potensial RE dari A1 − A3.
- Arus = −(mentah × 62,5 µV) / 2 kΩ, yaitu 31,25 nA per kode, skala penuh ±1000 µA.
- Batas: |E| ≤ 2 V dan kode DAC harus muat, laju 1 sampai 2000 mV/s, sampel 1 sampai 100 Hz, satu scan paling lama 60 menit.

## Protokol serial

| Perintah | Balasan |
|---|---|
| `HELLO` | `OK LECSENS 1.0 ADS=ADA` |
| `CV <E1 mV> <E2 mV> <laju mV/s> <scan> <diam ms> <Hz>` | `OK CV kal …`, baris `S`, lalu `END SELESAI` |
| `STOP` | `OK STOP`, lalu `END DIHENTIKAN` bila scan berjalan |
| `KAL` | `OK KAL <µV per kode> <E pada kode 0 dalam µV>` |
| `SET <E mV>` / `CELL 0` | Menahan sel pada E tetap untuk uji sel dummy, lalu memutusnya |
| `READ` | `R,<mentah arus>,<mentah RE>,<mentah DAC>` |

Baris data: `S,<ms>,<fase Q|F|B>,<scan>,<E setpoint µV>,<mentah arus>,<mentah RE>`. Q = diam di E1, F = menuju E2, B = kembali ke E1. Nilai −32768 berarti ADS gagal dibaca.

## Perlu dicek saat papan datang

1. `HELLO`, `KAL`, dan `READ` di Serial Monitor.
2. Elektroda tidak tersambung ke mana pun: arus harus datar dekat 0 µA sepanjang scan, maju dan mundur berimpit, tanpa puncak. E terukur tidak mengikuti setpoint karena RE mengambang, dan itu wajar. Nilai arus rata-rata di uji ini menjadi `offset_arus_uA`.
3. CE dan RE disambung, WE terbuka: arus tetap dekat 0 µA, tetapi E terukur harus mengikuti E setpoint. Ini menguji loop penguat kontrol dan pembacaan RE.
4. Sel dummy resistor 2,2 kΩ dari CE+RE ke WE: grafik CV berupa garis lurus melewati titik nol dengan kemiringan 1/R, sekitar ±455 µA pada ±1,0 V. Resistor 1 kΩ pada jendela ±1,0 V menyentuh batas skala ±1000 µA, jadi pakai 1 kΩ hanya dengan `SET 500`.
5. Arah tanda arus dan potensial: ukur larutan redoks yang sama dengan Rodeostat atau EmStat. Bila kurva terbalik, ubah `tanda_arus` atau `tanda_potensial` di `konfigurasi.json`.

## Uji yang sudah dijalankan

- Firmware lolos kompilasi dengan core esp32 3.3.12, board Nologo ESP32C3 Super Mini. Belum dicoba di papan.
- `python lecsens_gui.py --uji`: simulator, 2 scan −0,3 sampai 0,4 V. CSV berisi fase Q, F, B dan scan 1 dan 2. Excel berjudul "CV i vs E Scan 1" dan "Scan 2" dengan satuan V dan µA. Lulus.
- Format bingkai DAC8551 dan kode register ADS1115 diambil dari datasheet TI SLAS429E dan SBAS444E.
