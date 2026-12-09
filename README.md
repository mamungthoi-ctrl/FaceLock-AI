# FaceLock AI — Mở khóa Khuôn mặt chuẩn Apple Face ID cho Windows 10/11

> **Tác giả:** [mamungthoi-ctrl](https://github.com/mamungthoi-ctrl)  
> **Phiên bản:** `v1.6.0` • **100% Offline** • **Windows 10/11 x64** • **165 FPS Crystal Liquid Glass**

Ứng dụng mở khóa máy tính Windows bằng khuôn mặt dùng webcam thường, kết hợp **OpenCV YuNet + SFace 128-D**, **MediaPipe 3D Anti-Spoof Liveness**, **Windows Credential Provider V2 (C++20 COM DLL)** cho màn hình khóa gốc **`Win + L` & bật nguồn máy**, giao diện **Apple Liquid Glass Dynamic Island 165 FPS** và **Chống nhìn trộm phía sau (Privacy Guard)**.

---

## Tải bộ cài nhanh (không cần cài Python hay Visual Studio)

👉 Tải trực tiếp **`FaceLockAI_Setup_v1.6.0.exe`** tại mục **[GitHub Releases](https://github.com/mamungthoi-ctrl/FaceLock-AI/releases/latest)**

1. Chạy `FaceLockAI_Setup_v1.6.0.exe` → **Next → Install → Finish** *(nếu Windows SmartScreen hiện cảnh báo do chưa ký số thương mại, chọn **More info → Run anyway**)*.
2. Mở **FaceLock AI** → bấm **Đăng ký khuôn mặt** (5 góc) → **Đặt mã PIN dự phòng**.
3. Vào tab **Màn hình khóa gốc (Win+L)** → bấm **Lưu mật khẩu Windows (DPAPI)** để dùng mở khóa ngay ở **`Win + L`** và khi bật nguồn máy.

---

## Tính năng nổi bật

- **Mở khóa gốc Windows (`Win + L` & khởi động máy)**:
  - Tích hợp chính thức qua **Windows Credential Provider V2 (`ICredentialProviderV2`)** biên dịch C++20 (`/MT`) + dịch vụ `NT AUTHORITY\SYSTEM` qua Named Pipe bảo mật DACL.
  - Hỗ trợ đầy đủ cả **Tài khoản Microsoft cá nhân (`MicrosoftAccount\email`)** (tự nhận diện email, xác thực `LOGON32_LOGON_INTERACTIVE`/`UNLOCK`, không chặn cảnh báo) lẫn **Tài khoản cục bộ Windows**.
  - Mật khẩu Windows được mã hóa phần cứng **DPAPI (`CRYPTPROTECT_LOCAL_MACHINE`) + entropy gắn với SID tài khoản**, luôn giữ nguyên ô Password gốc của Windows làm dự phòng.
  - Mở khóa `Win + L` xong **không quét lại lần 2** — chỉ lướt nhẹ viên thuốc **`Face ID • Đã mở khóa`** rồi tự biến mất.
- **Gia cố bảo mật cấp hệ thống (v1.2)**:
  - **Con dấu toàn vẹn HMAC-SHA256 + Windows DPAPI**: phát hiện & từ chối ngay nếu file `facelock_config.json` bị sửa trộm (hạ ngưỡng, chèn vector khuôn mặt giả hoặc xóa chữ ký).
  - **Chống giả mạo Named Pipe & leo thang đặc quyền (C++ DLL)**: cờ `SECURITY_ANONYMOUS` chặn Pipe Impersonation, xác minh PID/Token server phải đúng `NT AUTHORITY\SYSTEM`, `PIPE_REJECT_REMOTE_CLIENTS` chặn kết nối từ xa qua mạng, mã phiên `nonce` 128-bit `BCryptGenRandom` chống phát lại, xóa sạch mật khẩu trên RAM bằng `SecureZeroMemory` và biên dịch với `/GUARD:CF` + ASLR 64-bit + DEP.
  - **Chống dò brute-force `Win+L` + báo đột nhập**: khóa tạm 15 giây sau 3 lần sai, 120 giây sau 5 lần sai, tự chụp ảnh `winlogon_intruder_*.jpg` và báo đỏ trên Dynamic Island khi bạn quay lại máy.
- **AI Chống Giả Mạo Video/Ảnh Điện Thoại 3 Tầng (v1.3.0 — 100% Offline)**:
  - **Mạng Neural PAD kép (`MiniFASNetV2 2.7×` + `MiniFASNetV1SE 4.0×` trên ONNX Runtime, ~5 ms/khung)**: nhận diện và từ chối tức thì ảnh in, màn hình điện thoại/tablet và video phát lại với độ chính xác >99% ngay cả trong phòng thiếu sáng.
  - **Thử thách chủ động ngẫu nhiên mật mã trên CẢ App lẫn `Win + L`**: mỗi lượt quét `Win + L` sinh ngẫu nhiên lệnh (`Xoay rõ sang TRÁI` / `Xoay rõ sang PHẢI` / `Nháy mắt 2 lần`) bằng `BCryptGenRandom` hiển thị trực tiếp lên màn hình khóa Windows — vô hiệu hóa hoàn toàn video quay sẵn.
  - **Phát hiện khung viền màn hình tự phát sáng + cắt ngay trên `Win + L`**: phát hiện màn hình điện thoại là chặn tức thì (không cho thử tiếp), chụp ảnh bằng chứng kẻ giả mạo và cộng lỗi chống dò brute-force.
- **AI phục hồi thiếu sáng & khử mờ camera (v1.2.2 — giữ nguyên 100% độ chặt bảo mật)**:
  - Tự động kích hoạt khi phòng tối, ngược sáng hoặc webcam mờ/lệch nét (0 ms trễ khi đủ sáng): **Bilateral khử nhiễu ISO** → **LAB Adaptive Gamma + CLAHE** giữ nguyên màu da → **Unsharp Masking** khử mờ có kiểm soát cho cả **YuNet**, **SFace 128-D** và **MediaPipe 3D Liveness**.
  - **Gom đa khung hình (Temporal Burst Fusion 2–4 khung)**: triệt tiêu nhiễu cảm biến khi phòng tối hoặc camera mờ, tự động loại bỏ lịch sử ngay nếu khuôn mặt đổi người, tuyệt đối không hạ ngưỡng `0.46` hay nới lỏng chống giả mạo 3D.
  - **Chống báo giả phòng tối + Tự bật Auto-Focus & Auto-Exposure warmup**: chuẩn hóa chuyển động chống khung hình đóng băng theo độ sáng và tự đánh thức lấy nét phần cứng webcam.
- **Bảo mật sinh trắc 128-D + Chống giả mạo đa tầng (~1 giây)**:
  - Đồng thuận đa góc **SFace 128-D** (ngưỡng chặt `0.46` + Top-3 consensus, sàn cứng `≥ 0.42` trên `Win+L`).
  - **Liveness 3D**: đo độ nhô mũi 3D (`depth_3d`), sắc độ da YCrCb chống ảnh in/màn hình lệch màu, nháy mắt thích nghi hoặc xoay/gật nhẹ đầu, thử thách ngẫu nhiên chống phát lại video, chặn phản xạ màn hình bóng, chặn 2 khuôn mặt đứng cùng lúc và chặn khung hình tĩnh đóng băng.
  - Tự đẩy sang khóa gốc Windows (`Win + L`) nếu sai mã PIN 3 lần hoặc phát hiện kẻ lạ.
- **Camera TẮT 100% khi làm việc bình thường**:
  - Đèn webcam tắt hoàn toàn, không tốn CPU/pin, không xung đột Zoom/OBS. Chỉ tự mở trong đúng nhịp quét mở khóa rồi tắt ngay lập tức.
- **Crystal Liquid Glass Dynamic Island (165 FPS — v1.6.0, lấy cảm hứng từ DynamicRust & iOS 26)**:
  - **Đồ họa kính lỏng trong suốt thực thụ ở 165 Hz/FPS** (tự nhận tần số quét thật qua Win32 `EnumDisplaySettingsW`): 4 chất liệu tùy chọn (**Liquid Glass**, **Crystal**, **Frosted**, **Smoked**), thanh chỉnh độ đục, **hào quang tự chiết xuất màu chủ đạo từ bìa nhạc**, viền khúc xạ specular 1.25px sắc nét và thấu kính di chuột tương tác.
  - **Trình phát nhạc toàn hệ thống (WinRT SMTC):** điều khiển trực tiếp Spotify, YouTube/Chrome, Edge, Apple Music, VLC với bìa album bo góc, sóng EQ 4 thanh, thanh tua nhạc kéo-thả trực tiếp, chuyển nhiều nguồn nhạc, lọc clip ngắn Web (TikTok/Shorts/Reels) và thanh âm lượng tích hợp.
  - **Lời bài hát đồng bộ trực tiếp (Live Synced Lyrics):** tự lấy lời chuẩn timestamp từ LRCLIB + cache đĩa cục bộ, hiển thị mượt cả trên viên thuốc thu gọn lẫn sân khấu 3 dòng mở rộng (có tinh chỉnh độ lệch `ms`).
  - **Volume Flyout cuộn chuột (CoreAudio COM 0ms):** lăn con lăn chuột ngay trên Island hoặc bấm phím loa Windows.
  - **Bộ tiện ích đa trang trên Island:** **FaceLock AI Hub** (Quét Face ID, Chống nhìn, Cử chỉ tay, Ẩn, Cài đặt), **Focus Pomodoro Timer** (5 / 15 / 25 / 45 phút + đếm ngược), **Kệ kéo-thả File (Drag & Drop File Shelf)** kéo file vào giữ tạm và kéo thả ra mọi ứng dụng Windows, **Theo dõi hệ thống (CPU / RAM / Pin)** + **Chấm bảo mật chuẩn iOS** (Camera xanh / Mic cam).
  - **Tính năng cao cấp:** tự ẩn khi chơi game / xem video toàn màn hình (**Fullscreen Auto-Hide**), **Ghost Mode** (`WDA_EXCLUDEFROMCAPTURE` ẩn khỏi OBS & ảnh chụp màn hình), thu gọn thành thanh mép trên 6px, di chuột bung mở rộng và kéo thả tự do có **hút nam châm** (giữ `Shift` để bỏ hút).
- **Privacy Display thế hệ mới — Kính mờ GPU Live Acrylic & Galaxy S26 (`Ctrl + Alt + P`, v1.5.0)**:
  - **Kính mờ GPU trực tiếp chuẩn Apple (Windows DWM Live Acrylic 165 FPS):** Làm mờ trực tiếp màn hình sống (video/ứng dụng phía sau không bị đóng băng), thiết kế tối giản chỉ với biểu tượng vector **`lock.shield.fill`** mượt mà, kèm 3 kiểu hiển thị (*Apple Live Acrylic* / *Frosted Dim* / *Galaxy S26 OLED Blackout*).
  - **Làm mờ tăng dần theo góc nhìn rời màn hình (`PrivacyScreen`):** quay đầu khỏi vùng an toàn (`±10°–30°`) màn hình mờ/tối mượt bằng lò xo `0.18s`, nhìn lại rõ tức thì.
  - **Vùng che kéo-thả linh hoạt (`Privacy-Display`):** chọn *Toàn màn hình*, *Hình chữ nhật*, *Hình vuông* hoặc *Hình tròn* kéo đặt riêng lên cửa sổ chat/ngân hàng/tài liệu mật.
- **Chống buồn ngủ / Ngủ gật, Chống mỏi vai & Nhắc giải lao khi ngồi lâu (v1.5.0 — tất cả tắt/bật độc lập)**:
  - **Chống ngủ gật & ngáp:** phát hiện nhắm mắt ngủ gật (`≥ 1.15s`), gục đầu ngủ gật (`pitch` chúi mạnh + mí nặng) và ngáp liên tục → báo động đỏ trên Dynamic Island + 2 tiếng bíp đánh thức.
  - **Chống mỏi vai / sai tư thế cổ-vai:** tự học hoặc lưu **Tư thế chuẩn** 1 chạm, nhắc khi cúi gù lưng, cúi quá sát màn hình hoặc nghiêng cổ lệch vai.
  - **Nhắc giải lao ngồi lâu:** đếm thời gian ngồi liên tục (`15–90 phút`), tự động reset khi bạn đứng dậy rời máy `≥ 3 phút`.
- **Phân tích Mắt & Cử chỉ tay / Vuốt chuyển Slide không chạm (v1.4.0 — gộp từ CamControl AI, tất cả tắt/bật độc lập)**:
  - **Phân tích Mắt (Eye Analytics)**: đo nhịp chớp mắt/phút (BPM), độ mở mắt Trái/Phải, hướng ánh nhìn, độ tập trung và PERCLOS mỏi mắt — nhắc nhẹ trên Dynamic Island khi khô mắt/mỏi mắt, kèm tùy chọn *Nháy mắt chuyển Slide* (tắt mặc định).
  - **Vuốt tay Trái / Phải chuyển Slide (`Ctrl + Alt + G`)**: xòe bàn tay hoặc giơ 3 ngón vẫy ngang để chuyển Slide PowerPoint / PDF / Google Slides (có công tắc đảo chiều & chỉnh độ nhạy), kèm **Điều khiển Media cơ bản** (xòe tay giữ: Play/Pause, ngón cái Lên/Xuống: Âm lượng) và **Cuộn trang 2 ngón** — chỉ nạp mô hình bàn tay khi bật và tắt hẳn camera khi tắt hết tính năng.

---

## Phím tắt nhanh

| Phím tắt | Chức năng |
| --- | --- |
| **`Win + L`** | Khóa Windows gốc & mở khóa bằng khuôn mặt |
| **`Ctrl + Alt + L`** | Gọi Dynamic Island quét ẩn Face ID (165 FPS) |
| **`Ctrl + Alt + P`** | Bật / Tắt nhanh chế độ **Chống nhìn trộm & Làm mờ Apple** |
| **`Ctrl + Alt + G`** | Bật / Tắt nhanh **Cử chỉ tay & Vuốt chuyển Slide** |
| **Chạm chuột mép trên giữa màn hình** | Gọi nhanh menu Dynamic Island |

---

## Chạy từ mã nguồn & Tự đóng gói

### 1. Chạy bản phát triển (Python 3.11 / 3.12)
```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -m face_lock.main
```
*(Mô hình AI sẽ tự động tải về thư mục `models/` trong lần chạy đầu tiên.)*

### 2. Chạy bộ kiểm thử tự động
```powershell
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -m pytest tests -v
```

### 3. Biên dịch DLL `Win+L` & Đóng gói `Setup.exe`
- Biên dịch C++ Credential Provider V2 (cần Visual Studio 2022 C++ Build Tools):
  ```powershell
  .\credential_provider\scripts\build_and_verify.ps1
  ```
- Đóng gói bộ cài độc lập `release\FaceLockAI_Setup_v1.6.0.exe` (cần PyInstaller + Inno Setup 6):
  ```powershell
  .\installer\build_setup.ps1
  ```

---

## Quyền riêng tư & Giấy phép

- **100% xử lý cục bộ trên máy tính của bạn** — không gửi bất kỳ ảnh, vector khuôn mặt hay dữ liệu nào ra ngoài Internet.
- Phát hành theo giấy phép **[MIT License](LICENSE)** — © 2026 **[mamungthoi-ctrl](https://github.com/mamungthoi-ctrl)**.
