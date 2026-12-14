# IR Database Converter CLI (`tools/ir_db_converter`)

Công cụ CLI độc lập (Python 3.10+ chuẩn, không cần `pip install`) để tải và chuyển đổi kho mã hồng ngoại mã nguồn mở (`SmartIR` + `Flipper-IRDB`) sang định dạng nén Tuya IR (`b64:...`) tương thích với cục **Tuya S11+ (`tuya_local`)**, xuất ra thư mục `tools/ir_db_converter/result/` để đẩy lên repo **Custom Component cài qua HACS**.

---

## 1. Cách dùng nhanh trên Windows (`.bat`)

Nhấp đúp `convert_ir_db.bat` để mở menu tương tác:

1. Tải **SmartIR** + Convert preset hãng phổ biến VN → `result/`
2. Tải **SmartIR + Flipper-IRDB** + Convert preset VN → `result/`
3. Tải **SmartIR + Flipper-IRDB** + Convert **TẤT CẢ** hãng → `result/`
4. Convert từ thư mục local (`sources/` hoặc nhập đường dẫn) → `result/`
5. Test chuyển đổi nhanh 1 mã Broadlink Base64 → Tuya `b64:`
6. Giải mã 1 mã Tuya Base64 (từ S11+) sang mảng xung `µs`

Hoặc truyền tham số CLI trực tiếp cho `convert_ir_db.bat`:

```bat
:: Tải SmartIR, lọc các hãng phổ biến tại VN, nén gzip và xuất ra result\
convert_ir_db.bat --fetch smartir --preset vn

:: Tải cả SmartIR + Flipper-IRDB, chỉ lấy Daikin, Panasonic, LG, Samsung, Sony
convert_ir_db.bat --fetch all --brands daikin,panasonic,lg,samsung,sony

:: Lấy toàn bộ hãng, chỉ lọc điều hòa & TV, xuất JSON không nén
convert_ir_db.bat --fetch all --preset all --categories climate,tv --no-gzip

:: Đổi nhanh 1 mã Broadlink Base64 sang mã Tuya gửi qua remote.send_command
convert_ir_db.bat --convert-broadlink "JgBQAAAB..."
```

---

## 2. Cấu trúc thư mục `result/` để đưa vào HACS Custom Component

Sau khi chạy xong, toàn bộ dữ liệu nằm gọn trong `tools/ir_db_converter/result/`:

```text
tools/ir_db_converter/result/
├── index.json
└── brands/
    ├── daikin.json.gz
    ├── lg.json.gz
    ├── panasonic.json.gz
    └── ...
```

### `index.json`
```json
{
  "schemaVersion": 1,
  "generatedAtUtc": "2026-11-29T12:00:00Z",
  "encoding": "tuya",
  "commandPrefix": "b64:",
  "gzipped": true,
  "stats": {
    "brandCount": 25,
    "profileCount": 420,
    "commandsConverted": 85000,
    "commandsSkipped": 0,
    "categories": { "climate": 180, "fan": 20, "tv": 220 }
  },
  "brands": [
    {
      "brandId": "daikin",
      "brand": "Daikin",
      "file": "brands/daikin.json.gz",
      "gzipped": true,
      "categories": ["climate"],
      "profileCount": 45,
      "sizeBytes": 18432
    }
  ]
}
```

### `brands/<brandId>.json.gz`
```json
{
  "schemaVersion": 1,
  "brandId": "daikin",
  "brand": "Daikin",
  "encoding": "tuya",
  "profiles": [
    {
      "id": "smartir_climate_1100",
      "source": "smartir",
      "sourceCode": "1100",
      "brandId": "daikin",
      "brand": "Daikin",
      "category": "climate",
      "models": ["ARC480A1"],
      "testCommand": "off",
      "climate": {
        "minTemp": 16,
        "maxTemp": 30,
        "precision": 1.0,
        "operationModes": ["cool", "heat", "dry", "fan_only"],
        "fanModes": ["auto", "low", "mid", "high"],
        "swingModes": ["off", "vertical"]
      },
      "commands": {
        "off": "b64:...",
        "cool.auto.24": "b64:..."
      }
    }
  ]
}
```

---

## 3. Lưu ý bản quyền nguồn dữ liệu

- **`smartHomeHub/SmartIR`**: MIT License (không dùng tên `"SmartIR"` làm tên sản phẩm/dịch vụ phái sinh).
- **`Lucaslhm/Flipper-IRDB`**: CC0-1.0 Universal (Public Domain).

---

## 4. Chạy Unit Test

```bat
python -m unittest discover -s tools\ir_db_converter -p "test_*.py" -v
```
