// Firmware potensiostat LecSens CV, ESP32-C3 Super Mini.
//
// Rangkaian: PCB/02_potensiostat_lecsens/RANCANGAN.md dan src/data_rangkaian.py.
//   DAC8551 lewat SPI: GPIO0 SYNC, GPIO4 SCLK, GPIO3 DIN. Penggeser level BSS138 ke 5 V.
//   ADS1115 0x48 lewat I2C: GPIO6 SDA, GPIO7 SCL. Semua kanal diferensial terhadap A3 (VMID):
//     A0-A3 = TIA_OUT - VMID (arus), A1-A3 = RE_BUF - VMID (potensial terukur), A2-A3 = DAC_OUT - VMID.
//   GPIO1 CELL_EN menutup saklar CE TS5A3166. R10 menariknya ke GND saat boot.
//
// Datasheet yang dipakai:
//   DAC8551 SLAS429E: DIN dibaca di tepi turun SCLK (7.5.1). Bingkai 24 bit: 6 bit kosong,
//     PD1 PD0 = 00 untuk operasi normal, lalu 16 bit data (7.5.2, Tabel 1). Keluaran berubah
//     pada tepi turun SCLK ke-24. SYNC harus rendah selama 24 tepi (7.5.3).
//   ADS1115 SBAS444E Tabel 8-3: MUX 001 = AIN0-AIN3, 010 = AIN1-AIN3, 011 = AIN2-AIN3,
//     PGA 010 = +-2,048 V, MODE 1 = sekali ukur, DR 110 = 475 SPS, COMP_QUE 11 = komparator mati.
//     Bit OS dibaca 1 saat tidak sedang konversi. LSB = FSR / 2^16 = 62,5 uV.
//
// Potensial sel di firmware ini memakai definisi RANCANGAN.md: E = DAC_OUT - VMID.
// Hubungan kode DAC ke E diukur ulang tiap awal scan lewat kanal A2-A3 (kalibrasi dua titik),
// jadi nilai VREF dan VMID yang sedikit meleset tidak menggeser potensial.
//
// Perintah dari PC, diakhiri baris baru:
//   HELLO                                   -> OK LECSENS <versi> ADS=ADA|HILANG
//   KAL                                     -> OK KAL <uV per kode> <E pada kode 0 dalam uV>
//   CV <E1 mV> <E2 mV> <laju mV/s> <siklus> <diam ms> <sampel Hz>
//                                           -> OK CV, baris S, lalu END
//   STOP                                    -> OK STOP, lalu END bila scan berjalan
//   SET <E mV>                              -> OK SET, sel tersambung pada E tetap (uji sel dummy)
//   CELL 0                                  -> OK CELL 0, sel diputus
//   READ                                    -> R,<mentah arus>,<mentah E RE>,<mentah E DAC>
// Baris data scan:
//   S,<ms sejak scan mulai>,<fase Q|F|B>,<siklus mulai 1>,<E setpoint uV>,<mentah arus>,<mentah E RE>
//   Q = diam di E1, F = menuju E2, B = kembali ke E1. Nilai mentah -32768 berarti ADS gagal dibaca.
//   Arus = -(mentah x 62,5 uV) / RF, tegangan RE = mentah x 62,5 uV. Konversi dilakukan di PC.

#include <SPI.h>
#include <Wire.h>

static const char *VERSI = "1.0";
static const int PIN_SYNC = 0;
static const int PIN_CELL = 1;
static const int PIN_DIN = 3;
static const int PIN_SCLK = 4;
static const int PIN_SDA = 6;
static const int PIN_SCL = 7;
static const uint8_t ADS = 0x48;

static const uint16_t MUX_ARUS = 0x1;  // AIN0-AIN3
static const uint16_t MUX_RE = 0x2;    // AIN1-AIN3
static const uint16_t MUX_DAC = 0x3;   // AIN2-AIN3
// OS=1, PGA 010 (+-2,048 V), MODE=1, DR 110 (475 SPS), COMP_QUE 11
static const uint16_t CFG_DASAR = 0x8000 | (0x2 << 9) | 0x0100 | (0x6 << 5) | 0x0003;
// 475 SPS = 2105 us, ditambah 10% toleransi laju data dan sedikit cadangan
static const uint32_t KONVERSI_US = 2400;
static const int16_t GAGAL = -32768;

SPISettings spiDac(250000, MSBFIRST, SPI_MODE1);  // data dibaca DAC di tepi turun SCLK
bool adsAda = false;

// Kalibrasi: E (uV) = kal_a * kode + kal_b
double kal_a = 4096000.0 / 65536.0;  // perkiraan awal dari VREF 4,096 V
double kal_b = -2508000.0;           // perkiraan awal VMID 2,508 V
bool kalOk = false;

// ------------------------------------------------------------------ perangkat keras

void tulisDac(uint16_t kode) {
  SPI.beginTransaction(spiDac);
  digitalWrite(PIN_SYNC, LOW);
  SPI.transfer(0x00);  // 6 bit kosong dan PD1 PD0 = 00
  SPI.transfer(kode >> 8);
  SPI.transfer(kode & 0xFF);
  digitalWrite(PIN_SYNC, HIGH);
  SPI.endTransaction();
}

bool adsTulis(uint8_t reg, uint16_t nilai) {
  Wire.beginTransmission(ADS);
  Wire.write(reg);
  Wire.write(nilai >> 8);
  Wire.write(nilai & 0xFF);
  return Wire.endTransmission() == 0;
}

bool adsBaca(uint8_t reg, uint16_t &nilai) {
  Wire.beginTransmission(ADS);
  Wire.write(reg);
  if (Wire.endTransmission() != 0) return false;
  if (Wire.requestFrom(ADS, (uint8_t)2) != 2) return false;
  nilai = ((uint16_t)Wire.read() << 8) | Wire.read();
  return true;
}

bool adsMulai(uint16_t mux) {
  return adsTulis(0x01, CFG_DASAR | (mux << 12));
}

// Membaca hasil konversi yang sudah dimulai. Menunggu bit OS bila belum selesai.
int16_t adsAmbil() {
  uint32_t mulai = micros();
  uint16_t status;
  while (true) {
    if (!adsBaca(0x01, status)) return GAGAL;
    if (status & 0x8000) break;
    if (micros() - mulai > 5000) return GAGAL;
    delayMicroseconds(100);
  }
  uint16_t mentah;
  if (!adsBaca(0x00, mentah)) return GAGAL;
  return (int16_t)mentah;
}

int16_t adsUkur(uint16_t mux) {
  if (!adsMulai(mux)) return GAGAL;
  delayMicroseconds(KONVERSI_US);
  return adsAmbil();
}

void aturSel(bool sambung) {
  digitalWrite(PIN_CELL, sambung ? HIGH : LOW);
}

int32_t kodeUntuk(double e_uV) {
  return (int32_t)lround((e_uV - kal_b) / kal_a);
}

// Kalibrasi dua titik dengan sel terputus: tulis dua kode DAC, ukur DAC_OUT - VMID.
bool kalibrasi() {
  aturSel(false);
  const uint16_t kode[2] = {16384, 49152};
  double e[2];
  for (int i = 0; i < 2; i++) {
    tulisDac(kode[i]);
    delay(20);
    long jumlah = 0;
    for (int n = 0; n < 8; n++) {
      int16_t m = adsUkur(MUX_DAC);
      if (m == GAGAL) return false;
      jumlah += m;
    }
    e[i] = jumlah / 8.0 * 62.5;  // uV
  }
  double a = (e[1] - e[0]) / (kode[1] - kode[0]);
  // Kemiringan harus dekat 62,5 uV per kode. Jauh berbeda berarti DAC atau ADS bermasalah.
  if (a < 50.0 || a > 75.0) return false;
  kal_a = a;
  kal_b = e[0] - a * kode[0];
  kalOk = true;
  tulisDac((uint16_t)constrain(kodeUntuk(0.0), 0, 65535));
  return true;
}

// ------------------------------------------------------------------ scan CV

struct Scan {
  bool jalan = false;
  double e1, e2;      // uV
  double laju;        // uV per s
  int siklus;
  uint32_t diam_us, setengah_us, selang_us;
  uint32_t t0, tSampel, tDac;
  int tahap = 0;      // 0 menunggu sampel, 1 konversi arus, 2 konversi RE
  uint32_t tMulaiKonv;
  int16_t mentahI;
  double eSampel;
  char faseSampel;
  int siklusSampel;
} scan;

// Setpoint pada waktu t (us sejak scan mulai). Mengembalikan false bila scan sudah selesai.
bool setpoint(uint32_t t, double &e, char &fase, int &k) {
  if (t < scan.diam_us) {
    e = scan.e1; fase = 'Q'; k = 1;
    return true;
  }
  uint64_t u = t - scan.diam_us;
  uint64_t periode = 2ULL * scan.setengah_us;
  uint64_t ke = u / periode;
  if (ke >= (uint64_t)scan.siklus) return false;
  uint64_t sisa = u % periode;
  k = ke + 1;
  if (sisa < scan.setengah_us) {
    e = scan.e1 + (scan.e2 - scan.e1) * (double)sisa / scan.setengah_us;
    fase = 'F';
  } else {
    e = scan.e2 - (scan.e2 - scan.e1) * (double)(sisa - scan.setengah_us) / scan.setengah_us;
    fase = 'B';
  }
  return true;
}

void selesaiScan(const char *alasan) {
  aturSel(false);
  tulisDac((uint16_t)constrain(kodeUntuk(0.0), 0, 65535));
  scan.jalan = false;
  Serial.printf("END %s\n", alasan);
}

void mulaiScan(double e1_mV, double e2_mV, double laju_mVs, int siklus, long diam_ms, int hz) {
  if (!adsAda) { Serial.println("ERR ADS tidak ditemukan"); return; }
  if (laju_mVs < 1 || laju_mVs > 2000) { Serial.println("ERR laju harus 1 sampai 2000 mV/s"); return; }
  if (siklus < 1 || siklus > 100) { Serial.println("ERR siklus harus 1 sampai 100"); return; }
  if (hz < 1 || hz > 100) { Serial.println("ERR sampel harus 1 sampai 100 Hz"); return; }
  if (e1_mV == e2_mV) { Serial.println("ERR E1 sama dengan E2"); return; }
  if (diam_ms < 0 || diam_ms > 600000) { Serial.println("ERR waktu diam 0 sampai 600000 ms"); return; }
  if (!kalibrasi()) { Serial.println("ERR kalibrasi DAC gagal"); return; }
  // Batas jendela: kode DAC harus muat, dan RE harus terbaca dalam rentang ADS +-2,048 V
  for (double e : {e1_mV, e2_mV}) {
    int32_t kode = kodeUntuk(e * 1000.0);
    if (kode < 0 || kode > 65535 || fabs(e) > 2000) {
      Serial.printf("ERR E %.0f mV di luar jangkauan alat\n", e);
      return;
    }
  }
  scan.e1 = e1_mV * 1000.0;
  scan.e2 = e2_mV * 1000.0;
  scan.laju = laju_mVs * 1000.0;
  scan.siklus = siklus;
  scan.diam_us = diam_ms * 1000UL;
  scan.setengah_us = (uint32_t)(fabs(scan.e2 - scan.e1) / scan.laju * 1e6);
  scan.selang_us = 1000000UL / hz;
  // Waktu dihitung dalam us 32 bit, jadi satu scan dibatasi 60 menit
  if (scan.diam_us / 1e6 + 2.0 * siklus * scan.setengah_us / 1e6 > 3600.0) {
    Serial.println("ERR durasi scan lebih dari 60 menit");
    return;
  }
  tulisDac((uint16_t)kodeUntuk(scan.e1));
  delay(5);
  aturSel(true);
  Serial.printf("OK CV kal %.3f %.0f\n", kal_a, kal_b);
  scan.t0 = micros();
  scan.tSampel = 0;
  scan.tDac = 0;
  scan.tahap = 0;
  scan.jalan = true;
}

void jalankanScan() {
  uint32_t t = micros() - scan.t0;
  double e; char fase; int k;
  bool masih = setpoint(t, e, fase, k);
  // DAC diperbarui tiap 1 ms supaya tangga potensial halus, jauh lebih rapat dari sampel
  if (t - scan.tDac >= 1000 || scan.tDac == 0) {
    scan.tDac = t;
    if (masih) tulisDac((uint16_t)constrain(kodeUntuk(e), 0, 65535));
  }
  if (scan.tahap == 0) {
    if (!masih) { selesaiScan("SELESAI"); return; }
    if (t >= scan.tSampel) {
      scan.eSampel = e; scan.faseSampel = fase; scan.siklusSampel = k;
      scan.tMulaiKonv = micros();
      if (adsMulai(MUX_ARUS)) {
        scan.tahap = 1;
      } else {
        // tMulaiKonv = 0 menandai konversi gagal dimulai, baris tetap dikirim dengan nilai GAGAL
        scan.mentahI = GAGAL;
        scan.tMulaiKonv = 0;
        scan.tahap = 2;
      }
    }
  } else if (scan.tahap == 1 && micros() - scan.tMulaiKonv >= KONVERSI_US) {
    scan.mentahI = adsAmbil();
    scan.tMulaiKonv = micros();
    if (!adsMulai(MUX_RE)) scan.tMulaiKonv = 0;
    scan.tahap = 2;
  } else if (scan.tahap == 2 && (scan.tMulaiKonv == 0 || micros() - scan.tMulaiKonv >= KONVERSI_US)) {
    int16_t mentahE = scan.tMulaiKonv == 0 ? GAGAL : adsAmbil();
    Serial.printf("S,%lu,%c,%d,%ld,%d,%d\n", (unsigned long)(scan.tSampel / 1000), scan.faseSampel,
                  scan.siklusSampel, (long)lround(scan.eSampel), scan.mentahI, mentahE);
    scan.tSampel += scan.selang_us;
    // Bila tertinggal lebih dari satu selang, lompat ke jadwal berikutnya agar tidak menumpuk
    if (micros() - scan.t0 > scan.tSampel + scan.selang_us) {
      scan.tSampel = ((micros() - scan.t0) / scan.selang_us + 1) * scan.selang_us;
    }
    scan.tahap = 0;
  }
}

// ------------------------------------------------------------------ perintah

String masukan;

void prosesPerintah(String p) {
  p.trim();
  p.toUpperCase();
  if (p == "HELLO") {
    Wire.beginTransmission(ADS);
    adsAda = Wire.endTransmission() == 0;
    Serial.printf("OK LECSENS %s ADS=%s\n", VERSI, adsAda ? "ADA" : "HILANG");
  } else if (p == "STOP") {
    Serial.println("OK STOP");
    if (scan.jalan) selesaiScan("DIHENTIKAN");
    aturSel(false);
  } else if (scan.jalan) {
    Serial.println("ERR scan berjalan, kirim STOP dulu");
  } else if (p == "KAL") {
    if (kalibrasi()) Serial.printf("OK KAL %.3f %.0f\n", kal_a, kal_b);
    else Serial.println("ERR kalibrasi DAC gagal");
  } else if (p.startsWith("CV ")) {
    double e1, e2, laju;
    int siklus, hz;
    long diam;
    if (sscanf(p.c_str() + 3, "%lf %lf %lf %d %ld %d", &e1, &e2, &laju, &siklus, &diam, &hz) == 6) {
      mulaiScan(e1, e2, laju, siklus, diam, hz);
    } else {
      Serial.println("ERR format CV <E1 mV> <E2 mV> <laju mV/s> <siklus> <diam ms> <Hz>");
    }
  } else if (p.startsWith("SET ")) {
    if (!kalOk && !kalibrasi()) { Serial.println("ERR kalibrasi DAC gagal"); return; }
    double e = p.substring(4).toDouble();
    int32_t kode = kodeUntuk(e * 1000.0);
    if (kode < 0 || kode > 65535 || fabs(e) > 2000) { Serial.println("ERR E di luar jangkauan"); return; }
    tulisDac((uint16_t)kode);
    delay(5);
    aturSel(true);
    Serial.printf("OK SET %.1f\n", e);
  } else if (p == "CELL 0") {
    aturSel(false);
    Serial.println("OK CELL 0");
  } else if (p == "READ") {
    int16_t i = adsUkur(MUX_ARUS), r = adsUkur(MUX_RE), d = adsUkur(MUX_DAC);
    Serial.printf("R,%d,%d,%d\n", i, r, d);
  } else if (p.length()) {
    Serial.printf("ERR PERINTAH %s\n", p.c_str());
  }
}

void setup() {
  pinMode(PIN_CELL, OUTPUT);
  aturSel(false);
  pinMode(PIN_SYNC, OUTPUT);
  digitalWrite(PIN_SYNC, HIGH);
  Serial.begin(115200);
  SPI.begin(PIN_SCLK, -1, PIN_DIN, -1);
  Wire.begin(PIN_SDA, PIN_SCL, 400000);
  Wire.beginTransmission(ADS);
  adsAda = Wire.endTransmission() == 0;
  if (adsAda) kalibrasi();
}

void loop() {
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n' || c == '\r') {
      if (masukan.length()) prosesPerintah(masukan);
      masukan = "";
    } else if (masukan.length() < 96) {
      masukan += c;
    }
  }
  if (scan.jalan) jalankanScan();
}
