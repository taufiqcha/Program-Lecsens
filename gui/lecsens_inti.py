"""Logika inti GUI potensiostat LecSens CV: protokol, konversi, simulator, simpan CSV dan Excel.

Protokol sama dengan `../firmware/lecsens_cv_esp32c3/lecsens_cv_esp32c3.ino`.
Format Excel sama dengan `bahan/lc.py`: satu lembar `Data CV`, pasangan kolom V dan uA per scan,
tegangan dibulatkan 0,01 V dan arus dirata-rata per langkah tegangan.
"""
import csv
import json
import math
import queue
import random
import threading
import time
from datetime import datetime
from pathlib import Path

FOLDER = Path(__file__).resolve().parent
KONFIG_BAWAAN = FOLDER / "konfigurasi.json"
GAGAL = -32768


def muat_konfigurasi(path=KONFIG_BAWAAN):
    with open(path, encoding="utf-8") as f:
        k = json.load(f)
    assert k["rf_ohm"] > 0 and k["lsb_uV"] > 0
    assert k["tanda_arus"] in (1, -1) and k["tanda_potensial"] in (1, -1)
    return k


def perintah_cv(e1_V, e2_V, laju_Vs, siklus, diam_s, hz):
    return (f"CV {round(e1_V * 1000)} {round(e2_V * 1000)} {round(laju_Vs * 1000)} "
            f"{int(siklus)} {round(diam_s * 1000)} {int(hz)}")


def urai_baris(baris):
    """Baris `S,...` menjadi dict. `END x` menjadi ('akhir', x). Lainnya ('pesan', teks)."""
    baris = baris.strip()
    if not baris:
        return None
    if baris.startswith("END"):
        return ("akhir", baris[3:].strip() or "SELESAI")
    if not baris.startswith("S,"):
        return ("pesan", baris)
    b = baris.split(",")
    if len(b) != 7 or b[2] not in ("Q", "F", "B"):
        return ("pesan", f"baris data cacat: {baris}")
    try:
        return {"ms": int(b[1]), "fase": b[2], "siklus": int(b[3]), "eset_uV": int(b[4]),
                "mentah_i": int(b[5]), "mentah_e": int(b[6])}
    except ValueError:
        return ("pesan", f"baris data cacat: {baris}")


def arus_uA(mentah, k):
    """I = (VMID - TIA_OUT) / RF. Kanal A0-A3 membaca TIA_OUT - VMID, jadi tanda bawaan -1."""
    if mentah == GAGAL:
        return math.nan
    return k["tanda_arus"] * mentah * k["lsb_uV"] / k["rf_ohm"] - k.get("offset_arus_uA", 0.0)


def potensial_V(mentah, k):
    """Potensial RE terukur, RE_BUF - VMID, mengikuti definisi E di RANCANGAN.md."""
    if mentah == GAGAL:
        return math.nan
    return k["tanda_potensial"] * mentah * k["lsb_uV"] * 1e-6


# ---------------------------------------------------------------- perangkat

class PerangkatSerial:
    """USB serial ke ESP32-C3. Baca dan tulis di satu thread, sambung ulang otomatis bila port hilang."""

    def __init__(self, port, baud=115200, pembuka=None):
        self.port = port
        if pembuka is None:
            import serial

            def pembuka():
                return serial.Serial(port, baud, timeout=0.1, write_timeout=0.5)
        self._buka = pembuka
        self.ser = self._buka()
        self.antrean = queue.Queue()
        self._keluar = queue.Queue()
        self._jalan = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _putus(self, alasan):
        try:
            self.ser.close()
        except Exception:
            pass
        self.ser = None
        while not self._keluar.empty():
            self._keluar.get_nowait()
        self.antrean.put(("putus", alasan))

    def _loop(self):
        sisa = b""
        while self._jalan or not self._keluar.empty():
            if self.ser is None:
                if not self._jalan:
                    break
                time.sleep(1.0)
                try:
                    self.ser = self._buka()
                except Exception:
                    continue
                sisa = b""
                self.antrean.put(("sambung", self.port))
                continue
            try:
                while not self._keluar.empty():
                    self.ser.write(self._keluar.get_nowait())
                if not self._jalan:
                    break
                potongan = self.ser.read(max(1, self.ser.in_waiting))
            except Exception as e:
                self._putus(str(e))
                continue
            if not potongan:
                continue
            sisa += potongan
            while b"\n" in sisa:
                baris, sisa = sisa.split(b"\n", 1)
                self.antrean.put(baris.decode("utf-8", "replace"))
        if self.ser is not None:
            try:
                self.ser.close()
            except Exception:
                pass

    def kirim(self, perintah):
        if self.ser is not None:
            self._keluar.put((perintah + "\n").encode())

    def tutup(self):
        self.kirim("STOP")
        self._jalan = False
        self._thread.join(timeout=1.5)


class PerangkatSimulasi:
    """Pengganti alat: sel dengan kapasitansi lapis ganda dan satu pasangan redoks, tanpa papan."""

    def __init__(self, konfig, percepat=1.0):
        self.k = konfig
        self.percepat = percepat
        self.antrean = queue.Queue()
        self._scan = None
        self._henti = threading.Event()

    def kirim(self, perintah):
        p = perintah.strip().upper()
        if p == "HELLO":
            self.antrean.put("OK LECSENS SIMULASI ADS=ADA")
        elif p == "STOP":
            self.antrean.put("OK STOP")
            if self._scan and self._scan.is_alive():
                self._henti.set()
        elif p.startswith("CV "):
            e1, e2, laju, siklus, diam, hz = [float(x) for x in p[3:].split()]
            self._henti.clear()
            self.antrean.put("OK CV kal 62.500 -2508000")
            self._scan = threading.Thread(target=self._jalankan,
                                          args=(e1 / 1000, e2 / 1000, laju / 1000, int(siklus), diam / 1000, hz),
                                          daemon=True)
            self._scan.start()
        else:
            self.antrean.put(f"ERR PERINTAH {p}")

    def _arus(self, e, arah, laju):
        cdl = 20.0 * laju * arah                       # uA, 20 uF
        e0, lebar, puncak = 0.05, 0.045, 180.0         # pasangan redoks fiktif
        x = (e - (e0 + 0.03 * arah)) / lebar
        far = arah * puncak * 4 * math.exp(-x) / (1 + math.exp(-x)) ** 2
        return cdl + far + 0.02 * e * 100 + random.gauss(0, 0.6)

    def _jalankan(self, e1, e2, laju, siklus, diam, hz):
        setengah = abs(e2 - e1) / laju
        total = diam + 2 * setengah * siklus
        t = 0.0
        mulai = time.monotonic()
        while t <= total and not self._henti.is_set():
            if t < diam:
                e, fase, k, arah = e1, "Q", 1, 0
            else:
                u = t - diam
                k = min(int(u // (2 * setengah)) + 1, siklus)
                s = u - (k - 1) * 2 * setengah
                if s < setengah:
                    e, fase, arah = e1 + (e2 - e1) * s / setengah, "F", 1 if e2 > e1 else -1
                else:
                    e, fase, arah = e2 - (e2 - e1) * (s - setengah) / setengah, "B", -1 if e2 > e1 else 1
            i = self._arus(e, arah, laju)
            mi = round(self.k["tanda_arus"] * i * self.k["rf_ohm"] / self.k["lsb_uV"])
            me = round(self.k["tanda_potensial"] * (e + random.gauss(0, 0.0003)) / (self.k["lsb_uV"] * 1e-6))
            self.antrean.put(f"S,{round(t * 1000)},{fase},{k},{round(e * 1e6)},{mi},{me}")
            t += 1.0 / hz
            tunggu = mulai + t / self.percepat - time.monotonic()
            if tunggu > 0:
                time.sleep(tunggu)
        self.antrean.put("END DIHENTIKAN" if self._henti.is_set() else "END SELESAI")

    def tutup(self):
        self._henti.set()


# ---------------------------------------------------------------- simpan

def nama_dasar(folder, sampel, ulang):
    aman = "".join(c if c.isalnum() or c in "-_" else "_" for c in sampel.strip()) or "sampel"
    Path(folder).mkdir(parents=True, exist_ok=True)
    return Path(folder) / f"{aman}_U{int(ulang):02d}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"


def simpan_csv(path, meta, sampel, k):
    """Semua titik mentah, termasuk fase diam. Baca dengan pandas.read_csv(path, comment='#')."""
    with open(path, "w", newline="", encoding="utf-8") as f:
        for kunci, nilai in meta.items():
            f.write(f"# {kunci}: {nilai}\n")
        w = csv.writer(f)
        w.writerow(["t_s", "fase", "scan", "E_setpoint_V", "E_terukur_V", "I_uA", "mentah_i", "mentah_e"])
        for s in sampel:
            e_ukur = potensial_V(s["mentah_e"], k)
            i = arus_uA(s["mentah_i"], k)
            w.writerow([f"{s['ms'] / 1000:.3f}", s["fase"], s["siklus"], f"{s['eset_uV'] / 1e6:.5f}",
                        "" if math.isnan(e_ukur) else f"{e_ukur:.5f}", "" if math.isnan(i) else f"{i:.4f}",
                        s["mentah_i"], s["mentah_e"]])


def per_scan(sampel, k, sumbu="setpoint"):
    """Daftar (E, I) per scan, tanpa fase diam. sumbu: 'setpoint' atau 'terukur'."""
    hasil = {}
    for s in sampel:
        if s["fase"] == "Q":
            continue
        e = s["eset_uV"] / 1e6 if sumbu == "setpoint" else potensial_V(s["mentah_e"], k)
        hasil.setdefault(s["siklus"], ([], []))
        hasil[s["siklus"]][0].append(e)
        hasil[s["siklus"]][1].append(arus_uA(s["mentah_i"], k))
    return [hasil[n] for n in sorted(hasil)]


def rapikan_seperti_lc(e, i):
    """Langkah lc.py: bulatkan E ke 0,01 V, rata-rata arus pada langkah berurutan yang sama."""
    keluar_e, keluar_i = [], []
    langkah, kumpul = None, []
    for ee, ii in zip(e, i):
        if math.isnan(ee) or math.isnan(ii):
            continue
        r = round(ee, 2)
        if r != langkah and kumpul:
            keluar_e.append(langkah)
            keluar_i.append(sum(kumpul) / len(kumpul))
            kumpul = []
        langkah = r
        kumpul.append(ii)
    if kumpul:
        keluar_e.append(langkah)
        keluar_i.append(sum(kumpul) / len(kumpul))
    return keluar_e, keluar_i


def simpan_excel(path, scan):
    """Tata letak sama dengan lc.py: baris 1 judul scan, baris 2 satuan, data mulai baris 3, grafik scatter."""
    import xlsxwriter
    wb = xlsxwriter.Workbook(str(path))
    ws = wb.add_worksheet("Data CV")
    judul = wb.add_format({"bold": True, "align": "center"})
    satuan = wb.add_format({"align": "center", "bottom": 1})
    grafik = wb.add_chart({"type": "scatter", "subtype": "smooth"})
    kolom = 0
    for n, (e, i) in enumerate(scan):
        e2, i2 = rapikan_seperti_lc(e, i)
        ws.write(0, kolom, f"CV i vs E Scan {n + 1}", judul)
        ws.write(1, kolom, "V", satuan)
        ws.write(1, kolom + 1, "µA", satuan)
        for r, (a, b) in enumerate(zip(e2, i2)):
            ws.write_number(2 + r, kolom, a)
            ws.write_number(2 + r, kolom + 1, b)
        if e2:
            grafik.add_series({"name": f"Scan {n + 1}",
                               "categories": ["Data CV", 2, kolom, 2 + len(e2) - 1, kolom],
                               "values": ["Data CV", 2, kolom + 1, 2 + len(e2) - 1, kolom + 1]})
        kolom += 2
    ws.insert_chart(1, kolom + 1, grafik)
    wb.close()
