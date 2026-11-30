# Free Fire Like Telegram Bot — Render

## Triển khai
1. Tạo GitHub repository mới và upload `main.py`, `requirements.txt`, `render.yaml`.
2. Vào https://render.com/ → New → Blueprint → kết nối repository.
3. Tạo Web Service từ `render.yaml`.
4. Trong Render Environment, đặt:
   - `BOT_TOKEN`: token bot mới lấy từ @BotFather.
   - `PUBLIC_URL`: URL Render của service, ví dụ `https://ten-service.onrender.com` (không có dấu `/` cuối).
   - `WEBHOOK_SECRET`: chuỗi bí mật ngẫu nhiên dài tối thiểu 32 ký tự.
   - `PROVIDER_URL`: endpoint API thật của nhà cung cấp.
5. Deploy và kiểm tra `https://ten-service.onrender.com/health`.
6. Mở bot Telegram, gửi `/start`.

## Biến môi trường
- `BOT_TOKEN`: bắt buộc, không đưa lên GitHub.
- `PUBLIC_URL`: URL HTTPS của Render service.
- `WEBHOOK_SECRET`: bí mật bảo vệ webhook.
- `PROVIDER_URL`: API thực hiện yêu cầu like.
- `PROVIDER_API_KEY`: tùy chọn, nếu nhà cung cấp yêu cầu Bearer token.
- `ADMIN_ID`: ID Telegram quản trị.
- `DAILY_LIMIT`: hạn mức mỗi người mỗi ngày (mặc định 3).
- `UID_COOLDOWN_SECONDS`: thời gian chờ cho cùng UID (mặc định 60 giây).

## Lưu ý quan trọng về like thật
Bot không tự tạo like. Nó gọi API nhà cung cấp đã cấu hình và chỉ báo thành công khi response có cờ thành công rõ ràng hoặc số lượt like được gửi lớn hơn 0. Cấu trúc response của từng nhà cung cấp khác nhau; nếu API RexAPI trả schema khác, cần điều chỉnh `is_provider_success()` theo tài liệu/response thực tế.

Không tự động retry yêu cầu timeout vì nhà cung cấp có thể đã xử lý request trước khi kết nối bị ngắt; retry có thể gây gửi trùng. Bot hiện giữ hạn mức trong RAM, nên hạn mức sẽ reset khi Render khởi động lại. Muốn hạn mức bền vững cần bổ sung PostgreSQL/Redis.

## Render Free
Web Service miễn phí có thể ngủ khi không có lưu lượng và khởi động lại chậm. Telegram webhook sẽ gọi vào URL khi có update, nhưng thời gian đánh thức có thể làm phản hồi chậm. Không cam kết uptime 100%.

## Bảo mật
- Token bot từng bị chia sẻ trong chat cần thu hồi tại @BotFather và tạo token mới.
- Không commit `.env`, token, API key hoặc webhook secret.
- Chỉ dùng UID; tuyệt đối không yêu cầu mật khẩu/OTP.
