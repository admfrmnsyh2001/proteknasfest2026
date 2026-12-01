UPLOAD ULANG KE HOSTINGER
=========================

Masalah sebelumnya:
- Proxy ke port 9090 sering DIBLOKIR Hostinger → hang / gagal
- Redirect Flask bisa mengarah ke http://31.97.221.170:9090/

Perbaikan:
- Backend sekarang lewat PORT 80:
  http://31.97.221.170/festival2026
- Host dipaksa proteknas.org agar address bar tidak pindah ke IP

LANGKAH WAJIB:
1. hPanel → Redirects: HAPUS semua redirect yang mengarah ke
   http://31.97.221.170:9090 (sangat penting!)

2. Upload ULANG file ini (timpa yang lama):
   public_html/festival2026/index.php
   public_html/festival2026/.htaccess

   Sumber di server:
   /root/proteknasfest26/deploy/hostinger-festival2026/

3. Test di browser (mode incognito):
   https://proteknas.org/festival2026/

4. Address bar harus TETAP:
   https://proteknas.org/festival2026/...

Jika muncul "Proxy error", kirim teks error yang tampil.
