# Hướng dẫn tích hợp FaceLock AI vào Màn hình khóa gốc Windows (`Win+L` / Boot Logon)

Bộ mã nguồn trong thư mục `d:\Dự án\FaceLock\credential_provider\` triển khai chuẩn **Microsoft Windows Credential Provider V2 (`ICredentialProviderV2`)** — cơ chế chính thống để thêm ô đăng nhập **FaceLock AI — Mở khóa Khuôn mặt** ngay trên màn hình khóa gốc `Win+L` và màn hình đăng nhập khi bật máy.

## Nguyên lý hoạt động & Bảo mật

1. **Giữ nguyên 100% ô Password gốc của Windows**: Không bao giờ khóa hay xóa đăng nhập bằng mật khẩu — bạn luôn có thể chuyển về nhập Password bất kỳ lúc nào.
2. **Camera TẮT hoàn toàn khi làm việc bình thường**: Dịch vụ `FaceLockAI_AuthService` (chạy quyền `NT AUTHORITY\SYSTEM`) giữ sẵn mô hình AI trong RAM nhưng **không mở webcam**. Camera chỉ tự bật đúng lúc `LogonUI.exe` gửi yêu cầu quét khi bạn chọn ô FaceLock AI trên màn hình `Win+L`, và **tắt ngay lập tức** sau khi mở khóa / hết 10 giây / khi bạn bấm chuyển sang ô Password.
3. **Không lưu mật khẩu dạng chữ thuần**: Mật khẩu Windows của bạn được kiểm tra hợp lệ qua API `LogonUserW`, sau đó mã hóa bằng **Windows DPAPI (`CryptProtectData`)** gắn với mã định danh tài khoản (`SID`). Khi nhận diện khớp khuôn mặt + chống ảnh giả Liveness 3D, DLL mới giải mã trong RAM, nạp vào `KERB_INTERACTIVE_UNLOCK_LOGON` gửi Windows `LSA` xác thực thật, rồi xóa sạch RAM bằng `SecureZeroMemory`.
4. **Đường ống nội bộ có phân quyền chặt**: `\\.\pipe\FaceLockAuthPipe` chỉ cho phép `SYSTEM` và `Administrators` kết nối (`D:(A;;GA;;;SY)(A;;GA;;;BA)`).

---

## Các bước cài đặt (5 phút)

### Bước 1: Đăng ký khuôn mặt & Lưu kho mật khẩu DPAPI trong FaceLock AI
1. Mở **`d:\Dự án\FaceLock\run.bat`**.
2. Nhấn **👤 Đăng ký khuôn mặt** để quét 5 góc khuôn mặt chủ nhân.
3. Chuyển sang tab **🪟 Màn hình khóa gốc (Win+L)** → nhấn **🔐 Lưu mật khẩu Windows (DPAPI)** và nhập đúng mật khẩu đăng nhập Windows của bạn (app sẽ xác thực mật khẩu với Windows trước khi mã hóa lưu).

### Bước 2: Cài Visual Studio C++ Build Tools (nếu máy chưa có)
Mở **PowerShell (Run as Administrator)** và chạy lệnh chính chủ Microsoft:
```powershell
winget install Microsoft.VisualStudio.2022.BuildTools --override "--quiet --wait --add Microsoft.VisualStudio.Workload.VCTools --includeRecommended"
```
*(Chờ vài phút cho đến khi cài xong, rồi đóng cửa sổ PowerShell cũ và mở lại cửa sổ mới).*

### Bước 3: Biên dịch `FaceLockCredentialProvider.dll` (64-bit)
Mở PowerShell tại `d:\Dự án\FaceLock\credential_provider\scripts` và chạy:
```powershell
.\build_and_verify.ps1
```
Nếu thành công sẽ tạo ra `d:\Dự án\FaceLock\credential_provider\build\Release\FaceLockCredentialProvider.dll`.

### Bước 4: Cài đặt vào màn hình khóa gốc Windows
Mở **PowerShell (Run as Administrator)** tại `d:\Dự án\FaceLock\credential_provider\scripts` và chạy:
```powershell
.\install_provider.ps1
```
Script sẽ tự động:
- Tạo **System Restore Point** an toàn trước khi thay đổi hệ thống.
- Chép DLL vào `C:\Windows\System32\FaceLockCredentialProvider.dll`.
- Đăng ký COM CLSID `{7A4D8F21-9B63-4C5E-A281-5F3C1E8D4209}` cho `LogonUI.exe`.
- Đăng ký & khởi chạy ngay dịch vụ nền `FaceLockAI_AuthService` (tự khởi động cùng máy ở quyền `SYSTEM`).

### Bước 5: Thử nghiệm ngay!
- Nhấn **`Win + L`** để ra màn hình khóa gốc Windows 11.
- Nhấn **Sign-in options** → chọn **FaceLock AI — Mở khóa Khuôn mặt**.
- Camera tự bật sáng → nhìn vào camera & nháy mắt/nghiêng nhẹ đầu → Windows mở khóa ngay và camera tắt tức thì!

---

## Gỡ cài đặt hoặc khôi phục an toàn
- Gỡ sạch 1 chạm: mở **PowerShell (Run as Administrator)** và chạy:
  ```powershell
  .\uninstall_provider.ps1
  ```
- Vì ô đăng nhập **Password gốc của Windows** luôn được giữ nguyên, nếu dịch vụ chưa chạy hoặc phòng quá tối bạn luôn có thể chọn lại biểu tượng **Password** để đăng nhập bình thường.
