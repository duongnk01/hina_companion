# Hina Companion

**Hina Companion** là tiện ích mở rộng (Integration) cho **Home Assistant**, giúp kết nối và đồng bộ dữ liệu nhà thông minh, điều khiển hồng ngoại/RF, tài khoản thành viên gia đình và thông báo đẩy với ứng dụng di động nhanh chóng và ổn định hơn.

---

## Cách 1: Cài đặt qua HACS (Khuyến nghị)

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=duongnk01&repository=hina_companion&category=integration)

1. Nhấn vào nút **Open HACS Repository** ở trên (hoặc làm thủ công theo các bước bên dưới):
   - Mở Home Assistant → **HACS**.
   - Nhấn biểu tượng menu **⋮** ở góc trên bên phải → chọn **Custom repositories**.
   - Dán đường dẫn sau vào ô **Repository**:
     ```text
     https://github.com/duongnk01/hina_companion
     ```
   - Ở mục **Type / Category**, chọn **Integration** → nhấn **Add**.
2. Tìm **Hina Companion** trong danh sách HACS, mở ra và nhấn **Download** ở góc dưới bên phải.
3. **Khởi động lại Home Assistant** khi HACS tải xong.

---

## Cách 2: Cài đặt thủ công (Manual)

1. Tải gói `hina_companion.zip` từ mục [Releases](https://github.com/duongnk01/hina_companion/releases) (hoặc tải thư mục `custom_components/hina_companion` từ repository này).
2. Giải nén và chép toàn bộ thư mục **`hina_companion`** vào đường dẫn `/config/custom_components/hina_companion` trên máy chủ Home Assistant của bạn (bên trong phải có sẵn file `manifest.json`, `__init__.py`, ...).
3. **Khởi động lại Home Assistant** để hệ thống nhận diện Integration mới.

---

## Bước cuối: Kích hoạt Integration trong Home Assistant

Sau khi hoàn tất **Cách 1** hoặc **Cách 2** và đã khởi động lại Home Assistant:

1. Vào **Settings (Cài đặt)** → **Devices & Services (Thiết bị & Dịch vụ)**.
2. Nhấn **+ Add Integration (Thêm Tích hợp)** ở góc dưới bên phải.
3. Tìm **Hina Companion** → chọn và nhấn **Submit / Xác nhận** để hoàn tất.

> **Lưu ý:** Bạn chỉ cần thêm **Hina Companion** một lần duy nhất cho mỗi Home Assistant. Sau khi kích hoạt, mục **Hina Companion** sẽ xuất hiện ở thanh menu bên trái để bạn theo dõi và quản lý khi cần.

## Protocol & API Documentation

Tài liệu đặc tả giao thức WebSocket, HTTP Endpoints, Push Notifications v2, Family Auth & Dynamic Branding cho client/SDK: [PROTOCOL.md](PROTOCOL.md).

