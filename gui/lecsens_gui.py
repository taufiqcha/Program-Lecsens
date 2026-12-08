"""GUI lokal potensiostat LecSens CV untuk ESP32-C3.

Pakai:
  python lecsens_gui.py          buka GUI
  python lecsens_gui.py --uji    uji otomatis dengan simulator, lalu menutup sendiri

Isian parameter sama dengan bahan/lc.py: E vertex 1, E vertex 2, scan rate, jumlah scan.
Setiap scan selesai, data tersimpan otomatis: CSV mentah dan Excel berformat sama dengan lc.py.
"""
import math
import sys
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import matplotlib
matplotlib.use("TkAgg")
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402

import lecsens_inti as inti  # noqa: E402

SIMULASI = "SIMULASI (tanpa alat)"
WARNA = ["#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd", "#8c564b", "#e377c2"]


def daftar_port():
    try:
        from serial.tools import list_ports
        return [p.device for p in list_ports.comports()]
    except ImportError:
        return []


class Aplikasi:
    def __init__(self, root, konfig, percepat_simulasi=1.0):
        self.root = root
        self.k = konfig
        self.percepat = percepat_simulasi
        self.alat = None
        self.mengukur = False
        self.sampel = []
        self.meta = {}
        self.berkas_terakhir = None
        self.ada_data_baru = False
        self.v_scan = []
        root.title("LecSens Potensiostat CV ESP32-C3")
        root.geometry("1200x720")
        root.protocol("WM_DELETE_WINDOW", self.tutup)
        self._bangun()
        self._muat_port()
        root.after(50, self._proses_antrean)
        root.after(300, self._perbarui_grafik)

    # ------------------------------------------------------------ tata letak

    def _bangun(self):
        kiri = ttk.Frame(self.root, padding=12)
        kiri.pack(side="left", fill="y")
        kanan = ttk.Frame(self.root, padding=6)
        kanan.pack(side="left", fill="both", expand=True)

        g = ttk.LabelFrame(kiri, text="Koneksi", padding=8)
        g.pack(fill="x")
        self.v_port = tk.StringVar()
        self.cb_port = ttk.Combobox(g, textvariable=self.v_port, width=28, state="readonly")
        self.cb_port.pack(fill="x")
        f = ttk.Frame(g)
        f.pack(fill="x", pady=2)
        ttk.Button(f, text="Muat ulang", command=self._muat_port).pack(side="left")
        self.b_hubung = ttk.Button(f, text="Hubungkan", command=self.hubung)
        self.b_hubung.pack(side="left", padx=4)
        self.v_status = tk.StringVar(value="Belum terhubung")
        ttk.Label(g, textvariable=self.v_status, wraplength=230).pack(anchor="w")

        g = ttk.LabelFrame(kiri, text="Sampel", padding=8)
        g.pack(fill="x", pady=6)
        self.v_sampel = tk.StringVar()
        self.v_ulang = tk.StringVar(value="1")
        self.v_catatan = tk.StringVar()
        self.v_folder = tk.StringVar(value=str(Path(__file__).resolve().parent / self.k["folder_data"]))
        for label, var, lebar in (("Nama sampel", self.v_sampel, 20), ("Ulangan ke", self.v_ulang, 6),
                                  ("Catatan", self.v_catatan, 20)):
            self._baris(g, label, var, lebar)
        f = ttk.Frame(g)
        f.pack(fill="x", pady=1)
        ttk.Label(f, text="Folder simpan", width=14).pack(side="left")
        ttk.Entry(f, textvariable=self.v_folder, width=12).pack(side="left")
        ttk.Button(f, text="Pilih", width=5, command=self._pilih_folder).pack(side="left")

        g = ttk.LabelFrame(kiri, text="Parameter CV", padding=8)
        g.pack(fill="x")
        b = self.k["bawaan"]
        self.v_e1 = tk.StringVar(value=str(b["e1_V"]))
        self.v_e2 = tk.StringVar(value=str(b["e2_V"]))
        self.v_laju = tk.StringVar(value=str(b["laju_Vs"]))
        self.v_siklus = tk.StringVar(value=str(b["siklus"]))
        self.v_diam = tk.StringVar(value=str(b["diam_s"]))
        self.v_hz = tk.StringVar(value=str(b["hz"]))
        for label, var in (("E vertex 1 (V)", self.v_e1), ("E vertex 2 (V)", self.v_e2),
                           ("Scan rate (V/s)", self.v_laju), ("Jumlah scan", self.v_siklus),
                           ("Diam di E1 (s)", self.v_diam), ("Sampel (Hz)", self.v_hz)):
            self._baris(g, label, var, 8)
        self.v_durasi = tk.StringVar()
        ttk.Label(g, textvariable=self.v_durasi, foreground="#555").pack(anchor="w")
        for v in (self.v_e1, self.v_e2, self.v_laju, self.v_siklus, self.v_diam):
            v.trace_add("write", lambda *a: self._hitung_durasi())
        self._hitung_durasi()

        g = ttk.LabelFrame(kiri, text="Eksekusi", padding=8)
        g.pack(fill="x", pady=6)
        f = ttk.Frame(g)
        f.pack(fill="x")
        self.b_mulai = ttk.Button(f, text="MULAI", command=self.mulai)
        self.b_stop = ttk.Button(f, text="STOP", command=self.stop, state="disabled")
        self.b_simpan = ttk.Button(f, text="Simpan Excel sebagai", command=self.simpan_sebagai, state="disabled")
        for w in (self.b_mulai, self.b_stop, self.b_simpan):
            w.pack(side="left", padx=2)
        self.v_info = tk.StringVar(value="SIAP")
        ttk.Label(g, textvariable=self.v_info, font=("", 13, "bold")).pack(anchor="w", pady=4)

        g = ttk.LabelFrame(kiri, text="Tampilan", padding=8)
        g.pack(fill="both", expand=True)
        self.v_sumbu = tk.StringVar(value="setpoint")
        ttk.Radiobutton(g, text="E setpoint", value="setpoint", variable=self.v_sumbu,
                        command=self._tandai).pack(anchor="w")
        ttk.Radiobutton(g, text="E terukur (RE)", value="terukur", variable=self.v_sumbu,
                        command=self._tandai).pack(anchor="w")
        self.f_scan = ttk.Frame(g)
        self.f_scan.pack(fill="both", expand=True, pady=4)

        self.fig = Figure(figsize=(7, 5), dpi=100)
        self.ax = self.fig.add_subplot(111)
        self.ax.set_xlabel("Potential (V)")
        self.ax.set_ylabel("Current (µA)")
        self.ax.set_title("LecSens Potensiostat CV")
        self.ax.grid(True, linestyle="--", alpha=0.6)
        self.kanvas = FigureCanvasTkAgg(self.fig, master=kanan)
        self.kanvas.get_tk_widget().pack(fill="both", expand=True)
        self.log = tk.Text(kanan, height=6, font=("Menlo", 10))
        self.log.pack(fill="x")

    def _baris(self, induk, label, var, lebar):
        f = ttk.Frame(induk)
        f.pack(fill="x", pady=1)
        ttk.Label(f, text=label, width=14).pack(side="left")
        ttk.Entry(f, textvariable=var, width=lebar).pack(side="left")

    def catat(self, teks):
        self.log.insert("end", time.strftime("%H:%M:%S ") + teks + "\n")
        if int(self.log.index("end-1c").split(".")[0]) > 500:
            self.log.delete("1.0", "101.0")
        self.log.see("end")

    def _muat_port(self):
        nilai = [SIMULASI] + daftar_port()
        self.cb_port["values"] = nilai
        usb = [p for p in nilai if "usbmodem" in p or "ttyACM" in p or p.startswith("COM")]
        self.v_port.set(usb[0] if usb else nilai[0])

    def _pilih_folder(self):
        d = filedialog.askdirectory(initialdir=self.v_folder.get())
        if d:
            self.v_folder.set(d)

    def _parameter(self):
        p = dict(e1=float(self.v_e1.get()), e2=float(self.v_e2.get()), laju=float(self.v_laju.get()),
                 siklus=int(self.v_siklus.get()), diam=float(self.v_diam.get()), hz=int(self.v_hz.get()))
        if p["e1"] == p["e2"] or p["laju"] <= 0 or p["siklus"] < 1 or p["diam"] < 0 or not 1 <= p["hz"] <= 100:
            raise ValueError
        return p

    def _hitung_durasi(self):
        try:
            p = self._parameter()
            total = p["diam"] + 2 * abs(p["e2"] - p["e1"]) / p["laju"] * p["siklus"]
            self.v_durasi.set(f"Durasi sekitar {total:.0f} s")
        except (ValueError, ZeroDivisionError):
            self.v_durasi.set("")

    # ------------------------------------------------------------ koneksi

    def hubung(self):
        if self.alat:
            if self.mengukur:
                messagebox.showwarning("Scan berjalan", "Hentikan scan dulu.")
                return
            self.alat.tutup()
            self.alat = None
            self.b_hubung.config(text="Hubungkan")
            self.v_status.set("Terputus")
            return
        port = self.v_port.get()
        try:
            self.alat = (inti.PerangkatSimulasi(self.k, self.percepat) if port == SIMULASI
                         else inti.PerangkatSerial(port))
        except Exception as e:
            messagebox.showerror("Gagal terhubung", f"{port}\n{e}")
            self.alat = None
            return
        self.b_hubung.config(text="Putuskan")
        self.v_status.set(f"Terhubung: {port}")
        self.catat(f"Terhubung ke {port}")
        self.alat.kirim("HELLO")

    # ------------------------------------------------------------ scan

    def mulai(self):
        if not self.alat:
            messagebox.showwarning("Belum terhubung", "Hubungkan alat atau pilih SIMULASI dulu.")
            return
        if not self.v_sampel.get().strip():
            messagebox.showwarning("Nama sampel kosong", "Isi nama sampel dulu.")
            return
        try:
            p = self._parameter()
            int(self.v_ulang.get())
        except (ValueError, ZeroDivisionError):
            messagebox.showwarning("Isian salah", "Periksa parameter CV dan nomor ulangan.")
            return
        self.sampel = []
        self.meta = {
            "alat": "LecSens CV ESP32-C3", "sampel": self.v_sampel.get(), "ulangan": self.v_ulang.get(),
            "catatan": self.v_catatan.get(), "mulai": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "E_vertex_1_V": p["e1"], "E_vertex_2_V": p["e2"], "scan_rate_V_s": p["laju"],
            "jumlah_scan": p["siklus"], "diam_s": p["diam"], "sampel_Hz": p["hz"],
            "RF_ohm": self.k["rf_ohm"], "port": self.v_port.get(),
        }
        self._buat_pilihan_scan(p["siklus"])
        self.mengukur = True
        self.b_mulai.config(state="disabled")
        self.b_stop.config(state="normal")
        self.b_simpan.config(state="disabled")
        self.v_info.set("MENGUKUR")
        perintah = inti.perintah_cv(p["e1"], p["e2"], p["laju"], p["siklus"], p["diam"], p["hz"])
        self.catat(perintah)
        self.alat.kirim(perintah)

    def stop(self):
        if self.mengukur and messagebox.askyesno("Stop", "Hentikan scan? Data sampai saat ini tetap disimpan."):
            self.alat.kirim("STOP")

    def _selesai(self, alasan):
        self.mengukur = False
        self.b_mulai.config(state="normal")
        self.b_stop.config(state="disabled")
        self.meta["akhir"] = alasan
        if self.sampel:
            dasar = inti.nama_dasar(self.v_folder.get(), self.v_sampel.get(), self.v_ulang.get())
            inti.simpan_csv(dasar.with_suffix(".csv"), self.meta, self.sampel, self.k)
            try:
                inti.simpan_excel(dasar.with_suffix(".xlsx"), inti.per_scan(self.sampel, self.k))
                self.catat(f"Tersimpan {dasar}.csv dan .xlsx, {len(self.sampel)} titik")
            except ImportError:
                self.catat(f"Tersimpan {dasar}.csv. Excel butuh pustaka xlsxwriter")
            self.berkas_terakhir = dasar
            self.b_simpan.config(state="normal")
            try:
                self.v_ulang.set(str(int(self.v_ulang.get()) + 1))
            except ValueError:
                pass
        self.v_info.set("SELESAI" if alasan == "SELESAI" else f"BERHENTI: {alasan}")
        self.ada_data_baru = True

    def simpan_sebagai(self):
        if not self.sampel:
            return
        path = filedialog.asksaveasfilename(defaultextension=".xlsx", filetypes=[("Excel", "*.xlsx")])
        if path:
            inti.simpan_excel(path, inti.per_scan(self.sampel, self.k, self.v_sumbu.get()))
            self.catat(f"Excel disimpan ke {path}")

    # ------------------------------------------------------------ data masuk

    def _proses_antrean(self):
        if self.alat:
            for _ in range(2000):
                try:
                    baris = self.alat.antrean.get_nowait()
                except Exception:
                    break
                h = inti.urai_baris(baris) if isinstance(baris, str) else baris
                if h is None:
                    continue
                if isinstance(h, dict):
                    if self.mengukur:
                        self.sampel.append(h)
                        self.ada_data_baru = True
                    continue
                jenis, teks = h
                if jenis == "akhir":
                    if self.mengukur:
                        self._selesai(teks)
                elif jenis == "putus":
                    self.v_status.set("Terputus, mencoba menyambung ulang")
                    self.catat(f"Koneksi terputus: {teks}")
                    if self.mengukur:
                        # ESP32 yang reset sudah memutus sel. Data yang sudah masuk disimpan.
                        self._selesai("KONEKSI TERPUTUS")
                elif jenis == "sambung":
                    self.v_status.set(f"Terhubung lagi: {self.v_port.get()}")
                    self.catat("Tersambung lagi")
                    self.alat.kirim("HELLO")
                else:
                    self.catat(teks)
                    if teks.startswith("ERR") and self.mengukur and not self.sampel:
                        self._selesai(teks)
        self.root.after(50, self._proses_antrean)

    # ------------------------------------------------------------ grafik

    def _buat_pilihan_scan(self, n):
        for w in self.f_scan.winfo_children():
            w.destroy()
        self.v_scan = []
        for i in range(n):
            v = tk.BooleanVar(value=True)
            ttk.Checkbutton(self.f_scan, text=f"Lihat Scan {i + 1}", variable=v,
                            command=self._tandai).pack(anchor="w")
            self.v_scan.append(v)

    def _tandai(self):
        self.ada_data_baru = True

    def _perbarui_grafik(self):
        if self.ada_data_baru:
            self.ada_data_baru = False
            self._gambar()
        self.root.after(300, self._perbarui_grafik)

    def _gambar(self):
        scan = inti.per_scan(self.sampel, self.k, self.v_sumbu.get())
        for g in list(self.ax.lines):
            g.remove()
        for n, (e, i) in enumerate(scan):
            if n < len(self.v_scan) and not self.v_scan[n].get():
                continue
            self.ax.plot(e, i, color=WARNA[n % len(WARNA)], linewidth=1.3, label=f"Scan {n + 1}")
        self.ax.set_xlabel("Potential (V), " + ("setpoint" if self.v_sumbu.get() == "setpoint" else "RE terukur"))
        if self.ax.lines:
            self.ax.legend(fontsize="small", loc="best")
        elif self.ax.get_legend():
            self.ax.get_legend().remove()
        self.ax.relim()
        self.ax.autoscale_view()
        self.kanvas.draw_idle()
        if self.mengukur and self.sampel:
            s = self.sampel[-1]
            i = inti.arus_uA(s["mentah_i"], self.k)
            self.v_info.set(f"MENGUKUR scan {s['siklus']}  E {s['eset_uV'] / 1e6:+.3f} V  I {i:+.2f} µA")

    def tutup(self):
        if self.mengukur:
            if not messagebox.askyesno("Keluar", "Scan masih berjalan. Hentikan dan keluar?"):
                return
            self.alat.kirim("STOP")
            self._selesai("APLIKASI DITUTUP")
        if self.alat:
            self.alat.tutup()
        self.root.destroy()


def uji_otomatis(app, root):
    """Simulator, 2 scan -0,3 sampai 0,4 V pada 0,5 V/s dipercepat 10 kali, lalu periksa CSV dan Excel."""
    import tempfile
    import pandas as pd
    folder = tempfile.mkdtemp(prefix="uji_lecsens_")
    app.v_port.set(SIMULASI)
    app.v_sampel.set("uji simulasi")
    app.v_folder.set(folder)
    app.v_e1.set("-0.3")
    app.v_e2.set("0.4")
    app.v_laju.set("0.5")
    app.v_siklus.set("2")
    app.v_diam.set("0.5")

    def langkah(n=0):
        if n == 0:
            app.hubung()
            root.after(300, langkah, 1)
        elif n == 1:
            app.mulai()
            root.after(300, langkah, 2)
        elif app.mengukur:
            root.after(200, langkah, n + 1)
        else:
            periksa()

    def periksa():
        dasar = app.berkas_terakhir
        df = pd.read_csv(dasar.with_suffix(".csv"), comment="#")
        assert set(df["fase"]) == {"Q", "F", "B"}, set(df["fase"])
        assert sorted(df["scan"].unique()) == [1, 2]
        xl = pd.read_excel(dasar.with_suffix(".xlsx"), header=None)
        assert xl.iloc[0, 0] == "CV i vs E Scan 1" and xl.iloc[0, 2] == "CV i vs E Scan 2"
        assert xl.iloc[1, 0] == "V" and xl.iloc[1, 1] == "µA"
        maju = df[(df.fase == "F") & (df.scan == 1)]
        puncak = maju.loc[maju.I_uA.idxmax(), "E_setpoint_V"]
        app._gambar()
        app.kanvas.draw()
        app.fig.savefig(Path(folder) / "grafik_uji.png", dpi=80)
        print(f"UJI LULUS: {len(df)} titik, puncak anodik scan 1 pada {puncak:.3f} V, "
              f"Excel {xl.shape[0] - 2} baris, file {dasar}")
        app.tutup()

    root.after(300, langkah)


def main():
    konfig = inti.muat_konfigurasi()
    uji = "--uji" in sys.argv
    root = tk.Tk()
    app = Aplikasi(root, konfig, percepat_simulasi=10.0 if uji else 1.0)
    if uji:
        uji_otomatis(app, root)
    root.mainloop()


if __name__ == "__main__":
    main()
