# OfflinePDF2Word — %100 Çevrimdışı PDF'ten Word'e (.docx) Dönüştürücü

Bu depo, hiçbir bulut API veya internet bağlantısı gerektirmeden dijital ve taranmış PDF belgelerini düzenlenebilir `.docx` (OOXML) belgelerine dönüştüren yerel Windows masaüstü uygulamasının eksiksiz kaynak kodlarını içerir.

## Bilgisayara Python Kurmadan Hazır `.exe` Elde Etme (GitHub Actions)
1. Bu klasörün **içindeki tüm dosya ve alt klasörleri** GitHub'da yeni bir depoya yükleyin.
2. **Actions** sekmesine girin → **Build OfflinePDF2Word Windows Package** → **Run workflow** düğmesine tıklayın (`bundle_tesseract` seçili kalsın).
3. ~5–8 dakika sonra yeşil tik (`✓`) çıkınca çalışmaya tıklayıp en alttaki **Artifacts** bölümünden `OfflinePDF2Word-Windows-x64` paketini indirin.
4. İçinden çıkan `OfflinePDF2Word_Kurulum.exe` dosyasını kurun veya kurulumsuz `OfflinePDF2Word_Tasinabilir_Win64.zip` arşivini açıp `OfflinePDF2Word.exe`'ye çift tıklayın.
