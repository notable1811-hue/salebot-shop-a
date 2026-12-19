# Quy tắc tư vấn size (đã duyệt 17/11/2026)

Ví dụ mã POS dạng `4S26JLPL727`. Dữ liệu size nằm ở tab `BANG_SIZE` trong Sheet `BOT_DATA`.

1. Hỏi khách **một câu** xin chiều cao và cân nặng. Ví dụ: "รบกวนขอส่วนสูงกับน้ำหนักหน่อยนะคะ แอดเลือกไซส์ให้ค่ะ"
2. Chọn size theo **cân nặng**.
3. Cân nặng rơi đúng **mốc giữa 2 size** thì chọn **size lớn hơn**.
4. Khách **cao hơn mức tối đa** của size đó **từ 5cm trở lên** thì lên **1 size**.
5. Khách nói **có bụng** hoặc **thích mặc rộng** thì lên **1 size**.
6. Khách tự đưa **vòng ngực** thì ưu tiên số đo này: chọn size nhỏ nhất có **ngực áo ≥ ngực khách + 2 inch**. Khách đưa cm thì chia 2,54 để đổi sang inch.
7. Khách **ngoài bảng**, hoặc sau khi lên size thì vượt size lớn nhất: **không đoán**. Bot nói thật là chưa có size phù hợp và gắn thẻ `Cần sale`.
8. Size khách chọn **hết hàng** ở màu đó (xem **tất cả các kho** của cả 2 shop): **vẫn chốt đơn**, hẹn khách **10–15 ngày** theo quy tắc chung. Không đẩy khách sang màu hoặc size khác.
9. **Chỉ gửi ảnh bảng size** khi khách hỏi, hoặc khi khách đã tự đưa vòng ngực. Bình thường bot chỉ nói size gợi ý.
10. **Chỉ tư vấn các size có trong bảng.** PL727 có từ S đến 4XL, không chào 5XL.

## Nhận biết loại sản phẩm từ mã POS

Cấu trúc mã: `4S26` + `JL` + `PL` + `727` + `-BU-M`. Trong đó:
- `4S26`: mùa/năm.
- `JL`: mã kho/đội. Ví dụ `JL`, `HN`, `VC`, `BB`. Có mã kho dài 3 chữ như `HNT`.
- `PL`: kiểu dáng.
- `727`: số mẫu.
- `-BU-M`: màu và size.

| Ký hiệu | Kiểu dáng | Cột `loai` |
|---|---|---|
| PL | Áo polo | ao |
| AP | Áo phông | ao |
| SM | Áo sơ mi | ao |
| AN | Áo dài tay (không phải áo khoác) | ao |
| AK | Áo khoác | ao |
| VE | Vest | ao |
| VA | Váy | vay |
| QA | Quần dài | quan |
| QS | Quần ngắn | quan |
| BO | Bộ quần áo | bo |

Bot **được tư vấn và bán bình thường** cả những mã thuộc kho/đội khác, không chỉ mã `JL`.

**Mã đôi khi bị đặt sai so với kiểu dáng thật.** Khi sinh mô tả ảnh (bước 8), bot so ký hiệu trong mã với kiểu dáng nhìn thấy trên ảnh:
- **Khớp** thì điền `loai` theo bảng trên.
- **Lệch nhau**, ví dụ mã ghi `QA` mà ảnh là váy, thì **ưu tiên theo ảnh** để điền `loai`, và ghi rõ "lệch mã" vào cột `mo_ta_anh` để đội kiểm tra lại.
- Cột `loai` trong Sheet là thứ bot dùng cuối cùng. Đội sửa ở đó thì bot theo đó.

## Thông số chính và thông số phụ theo loại sản phẩm

Bot xem cột `loai` ở tab `SAN_PHAM` (`ao`, `quan`, `vay`, `bo`) để biết sản phẩm là loại nào.

| Loại | Thông số chính (dùng để chọn size) | Thông số phụ (cột trong `BANG_SIZE`) |
|---|---|---|
| Áo | Cân nặng, chiều cao, vòng ngực (theo quy tắc 1–6) | Dài tay `dai_tay`, rộng vai `rong_vai`, dài áo `dai_ao` |
| Quần | **Vòng eo** `vong_eo` | Dài ống quần `dai_quan`, rộng ống quần `rong_ong_quan`, vòng hông `vong_hong` |
| Váy | Vòng ngực, cân nặng, chiều cao | Dài váy `dai_vay`, dài tay `dai_tay`, vòng eo `vong_eo`, rộng vai `rong_vai` |
| Bộ quần áo | Áo theo quy tắc của áo, quần theo vòng eo | Thông số phụ của cả áo và quần, ghi trên cùng 1 dòng |

Bot dùng thông số phụ như sau:
- **Trả lời khi khách hỏi**, ví dụ "áo dài bao nhiêu?" hay "ống quần rộng không?". Bot lấy đúng số trong bảng và ghi kèm đơn vị ở cột `don_vi`.
- **Kiểm tra lại size đã chọn** khi khách tự nói về một số đo phụ, ví dụ "tay tôi dài", "vai tôi rộng 19 inch", "hông tôi 40". Nếu size đã chọn không vừa với số đo đó, bot lên 1 size, nhưng chỉ khi size mới **vẫn nằm trong bảng**. Nếu không, bot áp dụng quy tắc 7.
- Thông số phụ **không bao giờ thay** thông số chính khi chọn size ban đầu.

**Số trong bảng size là số đo trên sản phẩm** (đội đã xác nhận cho cả áo và quần).

### Cách chọn size quần (đã duyệt 17/11/2026)

1. **Khách cho vòng eo** (ví dụ "เอว 32" hoặc "eo 80cm"): chọn size nhỏ nhất có **vòng eo quần ≥ vòng eo khách**. Cm được đổi sang inch bằng cách chia 2,54.
2. **Khách chỉ cho chiều cao và cân nặng**: chọn theo cân nặng như áo. Nếu cân nặng rơi vào **vùng 2 size chồng nhau** (ví dụ 64–66kg vừa M vừa L) thì chọn **size lớn hơn**.
3. **Khách cho vòng hông**: kiểm tra **vòng hông quần ≥ vòng hông khách + 2 inch**. Không đủ thì lên 1 size, nếu size đó còn trong bảng.
4. **Khách hỏi dài quần hoặc rộng ống quần**: trả lời đúng số trong bảng. Khách cao hơn mức tối đa của size từ 5cm trở lên thì **báo trước là quần có thể hơi ngắn**, không tự lên size, vì lên size sẽ làm rộng eo.

## Ví dụ kiểm tra (sẽ thành test tự động ở Giai đoạn 2)

| Khách | Kết quả |
|---|---|
| 168cm, 65kg | L |
| 172cm, 60kg | L (mốc giữa M và L) |
| 178cm, 55kg | L (cao hơn mức của M tới 8cm) |
| 182cm, 72kg | XL |
| Vòng ngực 42 inch | 2XL |
| 185cm, 110kg | Chuyển sale |
