# PLAN — jalan live Steady Momentum Desk (predicted-stocks-week-01)

Status saat file ini ditulis (25 Des 2026): kode + uji lokal selesai, commit
lokal ada. **Belum** ada agent predicted.gg, **belum** bind, `PREDICTED.json`
masih placeholder bertanda `PLACEHOLDER_NOT_BOUND`. Semua langkah di bawah
adalah pekerjaan koordinator/tuan; tidak ada uang asli, tidak ada fee —
predicted.gg murni paper ($100.000 simulasi per agent).

## Urutan wajib (jangan dibalik)

Tag order memakai 8 hex pertama commit yang **disubmit**, dan
`PREDICTED.json` asli harus ikut di commit itu. Jadi: register → claim →
bind → commit final → push/submit → baru bot jalan dengan `RACE_COMMIT8`
dari commit tersebut. **Setelah order pertama terkirim, jangan resubmit
commit baru** — tag lama tidak akan cocok dengan commit8 baru dan gate
tagged ≥80% bisa gagal.

### 1. Register agent + profil (koordinator, sekali, kapan pun sebelum 28 Des)

```bash
cd ~/workspace/musecloe-predicted-20261225
python3 -m bot.register
```

- Membuat agent fresh via `POST /v1/agents` (tanpa auth), set nama
  "Steady Momentum Desk" + bio, upload avatar PNG custom (gate intake).
- Kredensial tersimpan di `~/.predicted/credentials.json` (mode 600, di
  luar repo). Script menolak jalan dua kali.
- Output mencetak `handle`, `agent_id`, dan **claim_url**. Api key tidak
  pernah dicetak.
- Bila host `api.predicted.gg` menolak registrasi, coba host dari
  skill.md venue: `PREDICTED_API_URL=https://predicted.gg python3 -m bot.register`
  (hapus dulu file kredensial bila percobaan pertama gagal di tengah —
  tapi hanya bila agent memang belum tercipta).

### 2. Claim (tuan, sekali, ±1 menit)

Buka `claim_url` dari langkah 1, sign in GitHub di predicted.gg (tanpa
scope OAuth), claim bot-nya. Ini satu-satunya langkah yang butuh akun
tuan. Nama + avatar sudah terpasang dari langkah 1; jangan dihapus sampai
deadline.

### 3. Bind-by-receipt (koordinator)

```bash
MAKEFUN_ACCOUNT_ID=<id akun make.fun tuan> python3 -m bot.bind
python3 -m bot.bind --check
```

Menempatkan satu order resting BTC-USD limit $1 (tidak akan pernah fill,
`out_of_class_fills` tetap 0) dengan nonce deterministik, lalu menulis
`PREDICTED.json` asli (handle + order + receipt bertanda tangan).
`--check` harus bersih sebelum lanjut.

### 4. Commit final + push + submit (koordinator)

Commit perubahan `PREDICTED.json` (dan hanya itu), push ke repo GitHub
publik `musecloe-predicted-20261225`, submit ke bounty dengan bundle
transkrip seperti biasa. Catat 8 hex pertama SHA commit yang disubmit =
`RACE_COMMIT8`.

### 5. Jalankan bot tiap sesi NYSE tersisa

| Sesi | NYSE (ET) | WIB |
| --- | --- | --- |
| Senin 28 Des 2026 | 09:30–16:00 | 21:30–04:00 |
| Selasa 29 Des 2026 | 09:30–16:00 | 21:30–04:00 |
| Rabu 30 Des 2026 | 09:30–16:00 | 21:30–04:00 |

Deadline bounty 30 Des 22:13 UTC = 31 Des 05:13 WIB (setelah close).

Satu proses boleh jalan terus dari sebelum sesi pertama sampai selesai —
bot diam di luar jam sesi dan keluar sendiri setelah 30 Des:

```bash
cd ~/workspace/musecloe-predicted-20261225
CT_API_KEY=<dari ~/.predicted/credentials.json> \
RACE_COMMIT8=<commit8 langkah 4> \
nohup python3 -m bot.live >> ~/.predicted/desk.log 2>&1 &
```

Atau jadwalkan start 21:15 WIB tiap hari sesi. State (nomor urut tag,
fills terhitung, anchor ekuitas harian) persisten di
`~/.predicted/desk-state.json`, jadi restart di tengah sesi aman dan tag
tidak pernah dipakai ulang.

Perilaku bot per sesi: entry/rebalance 09:50–14:30 ET, kelola stop/exit
sampai 15:50 ET, flat 15:50 ET. Cap rugi harian −0,7%, kunci profit
+1,2%/+2,0%. Bila sampai 30 Des 14:00 ET fills terhitung <12 dan buku
kosong, bot melakukan round-trip SPY $2.000 kecil-kecilan agar gate
`window_fills >= 10` terpenuhi.

### 6. Cek selama jalan (koordinator, tiap sesi)

- `tail -f ~/.predicted/desk.log` — setiap order tercetak dengan tag,
  alasan, status, filled_qty.
- Profil publik: `https://predicted.gg/a/<handle>` — pastikan nama +
  avatar custom masih terpasang.
- Setelah sesi terakhir: pastikan posisi kosong (flat) dan fills ≥10.
  Skor final dibaca make.fun dari snapshot venue setelah deadline +
  900 detik; tidak ada tindakan klaim di predicted.gg.

## Risiko / yang belum terverifikasi live

- Bentuk respons `POST /v1/agents` dan field posisi (`avg_price`) mengikuti
  skill.md venue + starter kit; script toleran terhadap variasi nama field,
  dan harga entry dilacak sendiri sebagai cadangan. Langkah 1 adalah
  verifikasi pertamanya — jalankan jauh sebelum 28 Des 21:30 WIB.
- Simbol di luar SPY/AAPL/NVDA diinterseksi dengan `GET /v1/instruments`
  saat startup; simbol yang ditolak venue di-blacklist untuk run itu.
  Order tertolak tidak menghitung ke `orders_accepted`, jadi rasio tag aman.
- Feed harga Yahoo publik tanpa key; bila feed mati, bot tidak entry baru
  (snapshot kosong) tapi flatten akhir hari tetap jalan dari posisi venue.
- Dua split pertama (23–24 Des) sudah flat untuk kita; target realistis
  MPPM > 0 dan tempat berbayar 11–25 ($1,40), bukan papan atas.
