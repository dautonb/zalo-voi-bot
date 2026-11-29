# 🐶 Văn Voi - Zalo Group AI Bot (chạy hoàn toàn trên GitHub Actions)

Bot Zalo đóng vai **Văn Voi**, chú chó 8 tuổi trung thành, thông thái và lầy lội trong nhóm chat. Bot trả lời mọi câu hỏi chính xác nhưng giọng ngây thơ, hay vòi đu đủ / xoong cám / xương, và gửi kèm sticker sau mỗi câu trả lời.

- Python 3.11+, chỉ phụ thuộc thư viện `requests`.
- Chạy theo **phiên** trên GitHub Actions (Repo **Public** → phút chạy miễn phí).
- Trí nhớ (`state.json` + lịch sử từng nhóm) lưu ở một **Repo Private** riêng qua GitHub REST API.
- AI: OpenRouter, 1 model chính + 2 model dự phòng, đều là model free (ID kết thúc bằng `:free`).

## 1. Cách hoạt động

```
                     ┌────────────────────────── GitHub Repo PUBLIC (mã nguồn) ───────────────────────────┐
 Zalo nhóm           │  Actions: run-bot.yml  (schedule 5 phút + tự nối phiên bằng workflow_dispatch)      │
 @Voi câu hỏi ─────► │      └─ python bot.py  (1 phiên = 20400s ≈ 5h40)                                  │
      ▲              │            │ long-poll getUpdates  → trả lời trong vài giây                         │
      │              └────────────┼────────────────────────────────────────────────────────────────────────┘
      │ sendMessage               │                │ chat/completions
      │ + sendSticker             ▼                ▼
      └────────────── Zalo Bot API        OpenRouter (1 chính + 2 dự phòng)
                                  │
                                  │ đọc/ghi state.json, chats/{chat_id}.json (GitHub Contents API + PAT)
                                  ▼
                        GitHub Repo PRIVATE (trí nhớ)
```

Mỗi phiên:
1. Đọc `state.json` + kiểm tra repo trí nhớ thật sự là **private** (nếu public, bot từ chối chạy để không lộ lịch sử chat).
2. Long-poll `getUpdates` liên tục trong `RUN_DURATION_SECONDS` giây (mặc định **20400** ≈ 5 giờ 40 phút, dưới giới hạn 6 giờ/job của GitHub).
3. Mỗi tin nhắn: làm sạch `@TênBot` → gọi OpenRouter (kèm tối đa 16 tin gần nhất của nhóm) → đổi Markdown thành văn bản thuần → chia nhỏ nếu > 1900 ký tự → gửi tin → gửi sticker.
4. Hết giờ (hoặc bị huỷ bằng SIGTERM): lưu `last_offset` + lịch sử lên Repo Private rồi thoát với exit code 0.
5. Bước cuối của workflow tự kích hoạt phiên kế tiếp (`gh workflow run`), còn `schedule` mỗi 5 phút là lưới an toàn nếu chuỗi bị đứt. Nhờ `concurrency`, chỉ có **một** phiên chạy tại một thời điểm.

> **Phiên dài 20400 giây:** mỗi phiên chạy gần 5 giờ 40 phút nên bot gần như online liên tục; khoảng "nối phiên" chỉ xảy ra khoảng 4 lần mỗi ngày. Hệ quả cần nhớ:
> - **Đổi Secrets/Variables chỉ có hiệu lực ở phiên kế tiếp** (job đọc cấu hình lúc khởi động). Muốn áp dụng ngay: vào tab Actions → mở lần chạy đang chạy → **Cancel workflow**. Bot nhận SIGINT/SIGTERM nên vẫn lưu trí nhớ trước khi thoát, và phiên mới (đang xếp hàng từ `schedule`) sẽ bắt đầu ngay sau đó.
> - Bấm **Run workflow** khi đang có phiên chạy thì phiên mới chỉ **xếp hàng chờ**, không chạy song song (cố ý, để không có hai bot cùng poll một token).
> - Vì `schedule` 5 phút luôn có một lượt đang chờ và bị lượt sau thay thế, tab Actions sẽ hiện nhiều dòng **Canceled**. Đây chỉ là hiện tượng hiển thị, không ảnh hưởng gì. Nếu thấy rối, bạn có thể sửa `cron` thành `*/15 * * * *` hoặc `0 * * * *`.
> - Nếu muốn phiên ngắn hơn (ví dụ 240 giây), đặt biến `RUN_DURATION_SECONDS=240` (tuỳ chọn thêm `JOB_TIMEOUT_MINUTES=15`).

### Những điều cần biết về Zalo Bot API
- **Nhóm Zalo đang ở giai đoạn beta: bot chỉ nhận được tin khi có người `@mention` bot hoặc reply tin của bot.** Bot không thể "nghe" mọi tin trong nhóm, đây là giới hạn của Zalo chứ không phải của code.
- `getUpdates` hết thời gian chờ mà không có tin sẽ trả lỗi `408`: bot coi đó là bình thường.
- `getUpdates` và webhook loại trừ nhau. Nếu bot từng đặt webhook, Zalo trả `409`; bot tự gọi `deleteWebhook` rồi poll lại.
- Tài liệu Zalo mình tìm được không nói rõ `getUpdates` có tham số `offset` hay không. Vì vậy bot làm **hai lớp**: (1) nếu Zalo trả về `update_id`, bot lưu `last_offset = id + 1` và gửi lại ở lần poll sau (nếu Zalo báo lỗi 400 vì `offset`, bot tự bỏ tham số này); (2) luôn lưu 300 `message_id` gần nhất vào `state.json` để **không bao giờ trả lời trùng**, dù Zalo có hỗ trợ `offset` hay không.
- Giữa hai phiên có khoảng nối khoảng **20-40 giây** (khởi động runner), với phiên 20400 giây thì chỉ xảy ra khoảng 4 lần/ngày. Zalo giữ tin trong hàng đợi bao lâu thì mình không tìm thấy tài liệu chính thức.
- **Hạn mức gửi tin:** theo tài liệu của một số dự án cộng đồng, gói miễn phí của Zalo Bot giới hạn khoảng **3.000 tin nhắn gửi đi mỗi tháng** (hãy kiểm tra lại trong Zalo Bot Creator). Mỗi câu trả lời tốn 1 tin + 1 sticker (+ thêm nếu tin dài bị chia). Để tiết kiệm, đặt `STICKER_PROBABILITY=0.5`.

## 2. Cấu trúc dự án

```
.
├── bot.py                      # polling theo phiên, xử lý lệnh, điều phối
├── openrouter_client.py        # gọi OpenRouter + system prompt chú chó + format văn bản Zalo
├── github_storage.py           # đọc/ghi state.json & chats/{chat_id}.json lên Repo Private
├── requirements.txt            # requests
├── .gitignore
├── README.md
└── .github/workflows/run-bot.yml
```

## 3. Chuẩn bị (làm một lần)

### Bước 1. Tạo bot Zalo và lấy token
1. Trên Zalo, mở official account **Zalo Bot Manager** (hoặc mini app **Zalo Bot Creator**) → **Tạo bot**. Tên bot phải bắt đầu bằng "Bot" (ví dụ `Bot Voi`).
2. Zalo gửi cho bạn **Bot Token** (dạng `123456789:abc-xyz...`). Giữ kín token này.
3. **Mời bot vào nhóm:** trong trang thông tin bot chọn **"Mời Bot vào nhóm"** → gửi link vào nhóm → **trưởng nhóm** bấm link → **Xác nhận**. (Giao diện Zalo có thể thay đổi theo thời gian.)
4. Ghi lại **tên hiển thị chính xác** của bot (ví dụ `Bot Voi`) để dùng cho secret `BOT_NAME`.

### Bước 2. Lấy OpenRouter API key
Vào https://openrouter.ai → **Keys** → tạo key (dạng `sk-or-...`). Model mặc định dùng gói free nên không cần nạp tiền.

### Bước 3. Tạo Repo **Private** để lưu trí nhớ
1. GitHub → **New repository** → tên ví dụ `zalo-voi-memory` → chọn **Private** → tick **Add a README file** (để repo có sẵn nhánh mặc định) → **Create repository**.
2. Ghi lại `MEMORY_REPO` = `ten-github-cua-ban/zalo-voi-memory`.

### Bước 4. Tạo Fine-grained Personal Access Token (`PAT_TOKEN`)
1. GitHub → avatar → **Settings** → **Developer settings** → **Personal access tokens** → **Fine-grained tokens** → **Generate new token**.
2. **Resource owner**: tài khoản của bạn. **Expiration**: chọn thời hạn (nhớ gia hạn khi hết hạn, vì hết hạn bot sẽ báo lỗi 401).
3. **Repository access** → **Only select repositories** → chọn **chỉ** `zalo-voi-memory`.
4. **Repository permissions** → **Contents: Read and write** (Metadata: Read-only được tự thêm).
5. **Generate token** và sao chép token (`github_pat_...`).

### Bước 5. Tạo Repo **Public** chứa mã nguồn
1. GitHub → **New repository** → tên ví dụ `zalo-voi-bot` → chọn **Public**.
2. Đẩy mã nguồn lên:

```bash
cd zalo-voi-bot
git init -b main
git add .
git commit -m "Zalo Voi bot"
git remote add origin https://github.com/ten-github-cua-ban/zalo-voi-bot.git
git push -u origin main
```

### Bước 6. Dán Secrets vào Repo Public
Repo Public → **Settings** → **Secrets and variables** → **Actions** → tab **Secrets** → **New repository secret**:

| Secret | Giá trị |
|---|---|
| `ZALO_BOT_TOKEN` | Token bot Zalo (Bước 1) |
| `OPENROUTER_API_KEY` | Key OpenRouter (Bước 2) |
| `MEMORY_REPO` | `ten-github-cua-ban/zalo-voi-memory` (Bước 3) |
| `PAT_TOKEN` | Fine-grained token (Bước 4) |
| `BOT_NAME` | Tên hiển thị của bot trên Zalo, ví dụ `Bot Voi` (dùng để xoá `@Bot Voi` khỏi câu hỏi) |

### Bước 7. Bật Actions và chạy thử
1. Vào tab **Actions** của Repo Public. Nếu GitHub hỏi, bấm **"I understand my workflows, go ahead and enable them"**.
2. Chọn workflow **Run Zalo Dog Bot** → **Run workflow** → tick **"Chỉ kiểm tra token / repo / model"** → **Run workflow**.
3. Mở lần chạy đó và đọc log. Bạn cần thấy ✅ ở cả Zalo, GitHub và OpenRouter. Dòng ❌ cho biết chính xác cái gì sai (xem mục 7).
4. Chạy lại **Run workflow** lần nữa, **bỏ tick** kiểm tra. Bot bắt đầu chạy phiên đầu tiên và sau đó tự nối phiên liên tục.
5. Vào nhóm Zalo nhắn: `@Bot Voi chào Voi, 1 + 1 bằng mấy?` → Voi sẽ trả lời trong vài giây.

## 4. Lệnh trong nhóm

Gõ kèm `@tên bot` (hoặc reply tin của bot):

| Lệnh | Tác dụng |
|---|---|
| `/reset` hoặc `/xoa` | Xoá trí nhớ của nhóm đó (xoá `chats/{chat_id}.json` trên Repo Private) |
| `/help` | Hướng dẫn ngắn |
| `/id` | Hiện `chat_id` của nhóm (dùng cho `ALLOWED_CHAT_IDS`) |
| `/sticker <id>` | Gửi thử một sticker để kiểm tra sticker ID |

## 5. Cấu hình tuỳ chọn

Đặt ở **Settings → Secrets and variables → Actions → tab Variables** (không phải bí mật). Biến để trống thì bot dùng giá trị mặc định.

| Biến | Mặc định | Ý nghĩa |
|---|---|---|
| `RUN_DURATION_SECONDS` | `20400` | Thời lượng một phiên (giây). Mặc định ≈ 5 giờ 40 phút |
| `JOB_TIMEOUT_MINUTES` | `350` | Giới hạn thời gian của job (tối đa 360). Luôn để `JOB_TIMEOUT_MINUTES × 60` lớn hơn `RUN_DURATION_SECONDS` ít nhất vài phút, nếu không job bị GitHub huỷ trước khi bot kết thúc sạch |
| `AUTO_CHAIN` | bật | Đặt `false` để tắt việc tự nối phiên (khi đó chỉ còn `schedule`) |
| `OPENROUTER_MODEL` | `baidu/ernie-5.5-flash-preview:free` | Model chính (ID cụ thể trên OpenRouter) |
| `OPENROUTER_FALLBACK_MODELS` | `google/gemma-4-31b-it:free,google/gemma-4-26b-a4b-it:free` | Các model dự phòng, cách nhau bằng dấu phẩy, thử theo thứ tự. Đặt `none` để tắt dự phòng. Nên chỉ dùng ID `:free` để không bị tính tiền. (Biến cũ `OPENROUTER_FALLBACK_MODEL` dạng một model vẫn được đọc nếu bạn không đặt biến mới) |
| `MAX_TOKENS` | `1200` | Số token tối đa của mỗi câu trả lời (dư để model có chút "nghĩ" vẫn còn chỗ trả lời) |
| `STICKER_IDS` | 23 ID mặc định trong `bot.py` (`DEFAULT_STICKER_IDS`) | Danh sách sticker ID cách nhau bằng dấu phẩy (không cần dấu nháy); bot chọn ngẫu nhiên một cái sau mỗi câu trả lời. Để trống hoặc không đặt thì dùng ID mặc định. Đặt ở tab **Variables** (lỡ đặt ở tab Secrets thì bot vẫn đọc được) |
| `STICKER_PROBABILITY` | `1.0` | Xác suất gửi sticker (0 → 1). `0.5` = gửi một nửa số lần, tiết kiệm hạn mức; `0` = tắt hẳn sticker |
| `ALLOWED_CHAT_IDS` | (trống = mọi nhóm) | Chỉ trả lời các `chat_id` này, nên đặt để người lạ thêm bot vào nhóm khác không ăn hết hạn mức AI |
| `ALLOW_PRIVATE` | `true` | Có trả lời tin nhắn riêng (1-1) không |
| `MAX_HISTORY_MESSAGES` | `16` | Số tin gần nhất của mỗi nhóm được nhớ |
| `MAX_MESSAGE_AGE_SECONDS` | `0` (tắt) | Bỏ qua tin cũ hơn N giây (chống bị "dội" tin cũ sau khi bot ngưng lâu) |
| `SEND_TYPING` | `false` | Gửi trạng thái "đang soạn tin" (tốn thêm một lượt gọi API mỗi tin) |
| `SYSTEM_PROMPT` | (xem code) | Ghi đè hoàn toàn tính cách chú chó |
| `MEMORY_BRANCH` | (nhánh mặc định) | Nhánh của Repo Private nếu muốn dùng nhánh khác |
| `ZALO_USE_OFFSET` | `true` | Đặt `false` để không bao giờ gửi `offset` cho `getUpdates` |

Muốn đổi tính cách chú chó: sửa hằng số `DEFAULT_SYSTEM_PROMPT` trong `openrouter_client.py`, hoặc đặt biến `SYSTEM_PROMPT`.

### Lấy sticker ID
Bot gửi sticker sau mỗi câu trả lời bằng ID mặc định trong `bot.py` (`DEFAULT_STICKER_IDS`) hoặc danh sách trong biến `STICKER_IDS`. Sticker phải dùng **sticker ID** hợp lệ của Zalo (tài liệu Zalo tham chiếu trang https://stickers.zaloapp.com/). Một số người dùng báo ID của *cả gói* sẽ bị từ chối với lỗi `425 The sticker is invalid`. Mình không tự kiểm chứng được các ID này. Danh sách mặc định trong code gồm 23 ID do bạn cung cấp; ID nào bị Zalo từ chối thì bot tự bỏ qua trong phần còn lại của phiên, và log ghi rõ dòng `Gửi sticker thất bại`. Cách thêm hoặc thay ID:
1. Lấy một vài sticker ID theo hướng dẫn của Zalo Bot Platform.
2. Trong nhóm gõ `@Bot Voi /sticker <id>` để thử. Gửi được là dùng được.
3. Dán các ID dùng được vào biến `STICKER_IDS` (ví dụ `id1,id2,id3`).

Nếu một ID bị Zalo từ chối, bot ghi cảnh báo vào log và không dùng lại ID đó trong phiên đó. Câu trả lời vẫn có emoji 🐶🦴 do chính model viết.

### Về model (1 chính + 2 dự phòng)
Thứ tự thử: **`baidu/ernie-5.5-flash-preview:free`** (chính, đã chạy ổn định trong log của bạn) → **`google/gemma-4-31b-it:free`** → **`google/gemma-4-26b-a4b-it:free`**. Tiêu chí chọn: chỉ dùng ID `:free` (không bao giờ bị tính tiền), là dòng chat/instruct đa ngôn ngữ (Gemma 4 hỗ trợ hơn 140 ngôn ngữ), và **tránh** những loại hay trả nội dung rỗng: bộ định tuyến `openrouter/free` (chọn model ngẫu nhiên), các model suy luận như Nemotron, Ling 3.2 Flash, Flint (dùng hết `max_tokens` cho phần "nghĩ"), và các model chuyên code. Danh sách free của OpenRouter thay đổi liên tục, danh sách này chọn theo thông tin ngày 23/11/2026; mình chưa gọi thử các model này bằng key thật, nên hãy chạy `check_only` (mục 3, Bước 7) để xác nhận.

Cách bot xử lý lỗi:
- **Nội dung rỗng, 5xx, lỗi mạng:** chuyển sang model kế tiếp. Nếu chỉ còn một model thì thử lại 1 lần.
- **429 do nhà cung cấp phía sau của một model:** chuyển sang model kế tiếp.
- **429 do hạn mức chung của OpenRouter** (log có chữ `free-models-per-day` hoặc `free-models-per-min`): hạn mức này dùng chung cho mọi model `:free` nên thử model khác vô ích, và mỗi lượt lỗi còn bị tính thêm. Bot dừng ngay, Voi trả lời "Ẳng ẳng! Voi chạy nhiều quá mệt rồi...", và nghỉ 15 phút (hạn mức ngày) hoặc 20 giây (hạn mức phút) trước khi gọi lại.
- **404 (model bị gỡ):** bot bỏ model đó đến hết phiên và ghi log lỗi rõ ràng.
- **Một model lỗi 3 lần liên tiếp:** tạm bỏ qua 10 phút.

**Hạn mức của OpenRouter (rất quan trọng):** theo tài liệu OpenRouter, với tài khoản chưa nạp đủ $10, các model `:free` bị giới hạn **20 yêu cầu/phút và 50 yêu cầu/ngày** (reset 00:00 UTC), dùng chung cho mọi model free, và lượt lỗi cũng bị tính. Một nhóm hỏi hơn 50 lần/ngày sẽ chạm trần. Nạp một lần $10 credits sẽ nâng trần lên 1.000 yêu cầu/ngày và gọi model `:free` không trừ credits. Lệnh `check_only` cũng tốn 1 lượt cho mỗi model.

Để đổi model: đặt biến `OPENROUTER_MODEL` và/hoặc `OPENROUTER_FALLBACK_MODELS` (ví dụ `modelA:free,modelB:free`) rồi Cancel phiên đang chạy. Xem danh sách free hiện tại tại https://openrouter.ai/models?max_price=0 và nên chọn model KHÔNG có nhãn reasoning.

## 6. Dữ liệu lưu trên Repo Private

```
zalo-voi-memory/
├── state.json                 # {"last_offset": ..., "processed_ids": [300 id gần nhất]}
└── chats/
    └── {chat_id}.json         # {"chat_id", "updated_at", "messages": [≤16 tin gần nhất]}
```

- Chỉ ghi khi có thay đổi: phiên "im lặng" (không ai nhắn) **không tạo commit nào**.
- Trong phiên, bot ghi định kỳ (mỗi `FLUSH_INTERVAL_SECONDS`, mặc định 20 giây) sau khi đã trả lời, và ghi lần cuối khi hết phiên hoặc khi nhận SIGTERM/SIGINT (ví dụ bạn bấm Cancel workflow).
- Nếu tải lịch sử một nhóm bị lỗi tạm thời, bot vẫn trả lời (không có trí nhớ) và **không ghi đè** lịch sử cũ.

## 7. Xử lý sự cố

| Hiện tượng | Nguyên nhân / cách xử lý |
|---|---|
| Log: `Thiếu biến môi trường/Secrets: ...` | Chưa thêm secret đó (Bước 6). Tên phải đúng chính xác, phân biệt hoa/thường |
| `PAT_TOKEN sai hoặc đã hết hạn (HTTP 401)` | Tạo lại token ở Bước 4 và cập nhật secret |
| `Không thấy repo ... (HTTP 404)` | Sai `MEMORY_REPO`, hoặc PAT chưa được cấp quyền vào repo đó |
| `PAT_TOKEN không có quyền ghi` | Token thiếu **Contents: Read and write** |
| `Repo ... đang là PUBLIC` | Chuyển repo trí nhớ sang Private (bot từ chối chạy để không lộ chat) |
| `Zalo API lỗi 401/403` lúc `getMe` | Sai `ZALO_BOT_TOKEN` |
| Bot không trả lời trong nhóm | (1) Phải `@tên bot` hoặc reply tin của bot, không `@` thì Zalo không gửi tin cho bot. (2) Bot đã được thêm vào nhóm chưa? (3) `BOT_NAME` có đúng tên hiển thị không? (4) Nếu đã đặt `ALLOWED_CHAT_IDS`, `chat_id` của nhóm có trong danh sách không (dùng `/id` để xem)? |
| Câu hỏi còn dính `@Bot ...` | `BOT_NAME` sai hoặc thiếu |
| `getUpdates bị chặn (409)` | Đang có webhook; bot tự gọi `deleteWebhook`. Nếu vẫn lỗi, kiểm tra không có dịch vụ khác đang dùng cùng token |
| Bot trả lời trùng / "chia nhau" tin | Có hai nơi cùng poll một token (ví dụ bạn đang chạy bot ở máy cá nhân trong lúc Actions chạy). Tắt một bên |
| Bot không gửi sticker | Mở log của lần chạy và tìm các dòng sau khi bot khởi động. Trước hết nhớ rằng phiên dài 5 giờ 40 phút chỉ đọc cấu hình và dùng mã nguồn lúc khởi động, nên sau khi sửa code hoặc biến phải **Cancel phiên đang chạy**. Dòng `Sticker: N ID (...)` ngay sau `Zalo bot sẵn sàng` cho biết bot đang dùng ID từ biến `STICKER_IDS` hay ID mặc định trong code; không thấy dòng này nghĩa là phiên đang chạy bản code cũ. Nếu sau mỗi câu trả lời có dòng `Gửi sticker thất bại: Zalo API lỗi 425` thì ID sai/không hợp lệ (xem mục "Lấy sticker ID"); dòng `Đã gửi sticker` nghĩa là Zalo đã nhận lệnh. Bot cũng không gửi sticker khi câu trả lời là lời xin lỗi "Ẳng ẳng" (lỗi 429). Dùng `/sticker <id>` trong nhóm để thử riêng một ID |
| Voi luôn trả lời "Ẳng ẳng! mệt rồi" | Thường là chạm hạn mức **50 yêu cầu/ngày** của model free (xem log: `Chạm hạn mức CHUNG ... theo ngày`). Hạn mức reset 00:00 UTC; hoặc nạp một lần $10 credits để lên 1.000 yêu cầu/ngày |
| Không biết Actions đang chạy bản mã / model nào | Xem 3 dòng ngay sau `Zalo bot sẵn sàng` trong log của phiên: `Bản mã: ...` (phải là `2026-11-29-r5` hoặc mới hơn), `Model (thử lần lượt): ...` (danh sách model đang dùng) và `Hạn mức free OpenRouter hôm nay: đã dùng X/Y, còn Z`. Nếu log thấy model `openrouter/free`, hoặc dòng 429 kiểu `Model ... bị rate limit (429)` không kèm chữ `từ nhà cung cấp` / `Chạm hạn mức CHUNG`, nghĩa là phiên đang chạy **mã cũ**: kiểm tra đã commit và push mã mới lên Repo Public chưa, đã Cancel phiên đang chạy chưa, và biến `OPENROUTER_MODEL` / `OPENROUTER_FALLBACK_MODEL(S)` trong tab Variables có đang ghi đè không |
| Log có `Model ... không còn tồn tại (404)` | OpenRouter đã gỡ model đó (model free hay bị gỡ). Đổi `OPENROUTER_MODEL` / `OPENROUTER_FALLBACK_MODELS` |
| Bot ngừng chạy sau vài tuần | GitHub **tự tắt workflow `schedule` của Repo Public sau 60 ngày không có hoạt động** (commit...). Vào tab Actions → bật lại workflow rồi **Run workflow** (hoặc push một commit nhỏ) |
| Muốn dừng bot | Tạo biến `AUTO_CHAIN=false`, rồi bấm Cancel lần chạy hiện tại; hoặc Actions → workflow → **⋯ → Disable workflow** |

## 8. Bảo mật

- **Log của Repo Public ai cũng đọc được.** Vì vậy bot **không bao giờ log nội dung tin nhắn**: chỉ log metadata (độ dài, mã nhóm đã băm 6 ký tự). Mọi token đều bị che thành `***` kể cả trong traceback. Nếu bạn tự thêm `print`/log, đừng in nội dung chat hay secrets.
- Secrets của Actions không được truyền cho workflow chạy từ fork. Workflow này chỉ chạy bằng `schedule` / `workflow_dispatch`, nên người ngoài không thể kích hoạt.
- Chỉ cấp cho PAT quyền tối thiểu: **một** repo, **Contents: Read and write**. Đặt hạn dùng và nhớ gia hạn.
- Đặt `ALLOWED_CHAT_IDS` để chỉ nhóm của bạn dùng được bot.
- Lịch sử chat được gửi sang OpenRouter và nhà cung cấp model free. Đừng dùng bot cho thông tin nhạy cảm.

### Lưu ý về điều khoản sử dụng GitHub Actions
Điều khoản của GitHub (GitHub Terms for Additional Products and Features) quy định Actions dành cho quy trình phát triển phần mềm của repo đó, và nêu rõ ví dụ không nên dùng Actions như một phần của ứng dụng serverless; vi phạm có thể dẫn tới việc GitHub dừng job hoặc hạn chế quyền dùng Actions. Một con bot chat chạy gần như liên tục trên Actions có thể bị coi là nằm ngoài mục đích đó. Đây là rủi ro bạn nên tự cân nhắc (hãy đọc điều khoản hiện hành của GitHub), và nên có phương án dự phòng: cùng mã nguồn này chạy được trên VPS/máy cá nhân bằng `python bot.py` (chỉ cần đặt `RUN_DURATION_SECONDS` rất lớn hoặc bọc trong vòng lặp/systemd).

## 9. Chạy thử trên máy cá nhân (tuỳ chọn)

```bash
pip install -r requirements.txt
export ZALO_BOT_TOKEN='...' OPENROUTER_API_KEY='...' PAT_TOKEN='...'
export MEMORY_REPO='ten-github-cua-ban/zalo-voi-memory' BOT_NAME='Bot Voi'

python bot.py --check                 # kiểm tra token / repo / model rồi thoát
RUN_DURATION_SECONDS=60 python bot.py # chạy một phiên 60 giây
```

> Đừng chạy ở máy cá nhân trong lúc workflow trên GitHub đang chạy: hai bên cùng poll một token sẽ "chia nhau" tin nhắn.

Mã thoát: `0` khi phiên kết thúc bình thường; `1` khi cấu hình sai hoặc không dùng được Zalo / Repo Private (lúc đó chuỗi tự nối phiên dừng lại để bạn thấy lỗi, và `schedule` sẽ thử lại sau vài phút).
