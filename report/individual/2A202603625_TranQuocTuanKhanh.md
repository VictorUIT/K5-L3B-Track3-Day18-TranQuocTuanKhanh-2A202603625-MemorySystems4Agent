# Báo cáo cá nhân — Day18 Track3: Memory Systems for AI Agent

## Thông tin và cách tái hiện

- Họ và tên: Trần Quốc Tuấn Khanh
- MSSV: 2A202603625
- Link repo: https://github.com/VictorUIT/K5-L3B-Track3-DAY18-TranQuocTuanKhanh-2A202603625-MemorySystems4Agent
- Commit code đã chạy: `8bb323d` (`8bb323d6f9422cf110ddb733e93e90b92b9c37e8`) — log trong `lab/results/` được tạo từ đúng code của commit này
- Môi trường: Python 3.12.10, Windows 11 Pro (10.0.26200), chạy offline, không API key.
- Cài đặt và chạy (từ root repo):

```bash
python -m venv .venv && .venv\Scripts\Activate.ps1      # hoặc source .venv/bin/activate
python -m pip install -r lab/config/requirements.txt
set -o pipefail                                           # khi dùng Bash
python lab/tools/check_frozen.py
python lab/tools/test_lab.py lab/tests/autograder -q 2>&1 | tee lab/results/pytest-core.txt
python lab/tools/test_lab.py lab/tests/student -q 2>&1 | tee lab/results/pytest-student.txt
python lab/src/benchmark.py 2>&1 | tee lab/results/benchmark.txt
```

Log được lưu bằng biến thể Bash có `pipefail` (Git Bash trên Windows) vì `Tee-Object` của PowerShell 5.1 ghi UTF-16. Mã thoát cả bốn lệnh đều là 0.

## Thiết kế CP1–CP3

**Ba lớp nhớ tách biệt.**

| Lớp       | Nằm ở đâu                                                     | Phạm vi                            | Vai trò                                                |
| ---------- | ----------------------------------------------------------------- | ----------------------------------- | ------------------------------------------------------- |
| Short-term | `BaselineAgent.sessions` / `CompactMemoryManager.state` (RAM) | một thread                         | lịch sử nguyên văn của thread hiện tại           |
| Persistent | `state/profiles/<user>/User.md` (đĩa)                         | một user, qua mọi thread/instance | fact ổn định đã qua correction                     |
| Compact    | `summary` trong `CompactMemoryManager` (RAM)                  | một thread                         | thay phần lịch sử cũ bằng tóm tắt có giới hạn |

Persistent memory và summary phục vụ việc khác nhau: `User.md` trả lời câu recall ở thread mới; summary chỉ giảm lượng ngữ cảnh lặp lại trong một thread dài và không sống qua instance mới.

**Estimator** (`estimate_tokens`): `ceil(len(text.strip()) / 4)`, rỗng = 0, có nội dung ≥ 1. Cả hai agent, compact manager và benchmark cùng dùng hàm này, nên hai cột token so sánh được với nhau (nhưng không phải số token hoá đơn của model thật).

**Định dạng hồ sơ.** `User.md` là markdown đọc được bằng mắt, mỗi fact một dòng `- key: value` theo `PROFILE_FIELDS`:

```markdown
# User.md

- name: DũngCT
- location: Huế
- profession: MLOps engineer
- response_style: ngắn gọn và có ví dụ thực tế ... | ngắn gọn, có bullet và ví dụ thực chiến | ...
- favorite_drink: cà phê sữa đá
...
```

`UserProfileStore` có `read_text / write_text / edit_text / file_size` theo hợp đồng, cùng helper `facts()`, `upsert_fact()`, `apply_updates()`. Ghi file dùng `newline=""` để `\n` không bị đổi thành `\r\n` trên Windows, nên `file_size` khớp đúng số byte UTF-8. `edit_text` dùng `str.replace(..., 1)` và trả `False` nếu không tìm thấy chuỗi (không ghi lại file).

**Chính sách cập nhật** (`merge_facts`). Field đơn trị (tên, nơi ở, nghề, đồ uống, món ăn, thú cưng): giá trị mới **ghi đè**, đây chính là cơ chế correction. Field tích luỹ (`interests` ≤ 8 mục, `response_style` ≤ 3 mục): gộp mới trước cũ, bỏ trùng, có trần để `User.md` không phình vô hạn.

**Trích fact** (`extract_profile_updates`) dùng rule trên từng câu (`split_sentences`, `find_known_locations` của `vi_text.py`):

- Bỏ câu hỏi: có `?`, kết thúc bằng "gì/đâu/không/phải không...", hoặc mở đầu "Bạn có thể nhắc/Bạn có biết...".
- Bỏ câu giả định ("Nếu...") khi trích nơi ở/nghề.
- Nơi ở chỉ lấy khi câu có dấu hiệu cư trú (`ở/sống/nơi ở/chuyển`). Với mỗi địa danh, xét mệnh đề đứng trước (cắt ở dấu phẩy gần nhất) và phần đứng sau:
  - phủ định/cũ: "không còn", "không phải", "trước đó", "lúc đầu", "nhắc lại", "từ X sang" → bỏ X;
  - nhiễu: "X chỉ là...", "X để họp/công tác", "X như ví dụ cũ" → bỏ X.
    Chọn địa danh **cuối cùng không bị phủ định**, nên "không còn ở Đà Nẵng, giờ ở Huế" → Huế.
- Nghề: chức danh tiếng Anh `... engineer/manager/developer/...`. Trong câu có "đùa", chỉ nhận chức danh đứng sau "vẫn là"/"nghề ... là" → "Product manager chỉ là câu đùa, nghề của mình vẫn là backend engineer" → backend engineer.
- Tên chỉ lấy theo "mình tên là X" / "tên mình là X" và các từ viết hoa liền sau, để "con corgi **tên** Bơ" không bị lấy làm tên người dùng.

**Compact** (`CompactMemoryManager.append`). Sau mỗi message: nếu `estimate(summary) + Σ estimate(message) > threshold_tokens` **và** còn message cũ hơn `keep_messages`, thì chuyển phần cũ vào summary, giữ nguyên văn `keep_messages` message gần nhất, tăng counter của thread đó. Ngưỡng là điều kiện kích hoạt, không phải trần, vì một message rất dài vẫn được giữ nguyên trong phần recent.

`summarize_messages(messages, max_items, previous_summary)` tạo summary hai phần: `Facts:` (fact trích từ lời user, **gộp với Facts của summary trước** theo cùng chính sách correction) và `Earlier context:` (tối đa 6 ghi chú, 12 từ đầu mỗi lượt user). Nhờ kế thừa summary cũ, fact nói ở lượt đầu vẫn còn sau nhiều lần nén; kích thước summary bị chặn nên không phình theo độ dài hội thoại.

**Tách user/thread và bảo vệ đường dẫn.**

- `path_for`: ID chỉ gồm `[a-z0-9_-]` (và không phải tên thiết bị Windows như `CON`) được dùng nguyên làm tên thư mục. Mọi ID khác (`../../outside`, `C:/x`, chữ hoa, có dấu) được đổi thành slug an toàn + 8 ký tự SHA-256 của ID gốc, sau đó kiểm tra lại `resolve().is_relative_to(root)`. Không thể ghi ra ngoài `profiles/`, và `UserA`/`usera` không dùng chung file trên hệ thống file không phân biệt hoa thường.
- Advanced lưu compact memory theo khoá `(user_id, thread_id)`, nên hai user dùng cùng tên thread (ví dụ `fresh`) không bao giờ dùng chung lịch sử. Counter vẫn tra theo `thread_id` như interface.

**Luồng một lượt của Advanced** (`AdvancedAgent._reply_offline`): trích fact → `apply_updates` vào `User.md` → append câu user → đo prompt = `User.md` + summary + recent (câu hiện tại nằm trong recent, đếm đúng một lần) → trả lời từ `profile_store.facts()` đọc **trên đĩa** → append câu trả lời → cộng counter. Câu trả lời (`compose_offline_response`) chỉ nêu những field được hỏi và chỉ giá trị hiện tại, không liệt kê giá trị cũ.

**Baseline** (`BaselineAgent._reply_offline`) dựng fact tạm thời từ chính lịch sử thread hiện tại trên RAM, dùng chung bộ trích và bộ trả lời. Vì vậy hai agent khác nhau **chỉ** ở phạm vi nhớ: Baseline nhớ trong thread, quên ở thread mới, không tạo `User.md`. Prompt mỗi lượt = toàn bộ lịch sử thread.

## Hai bảng benchmark CP4

Nguồn: [`lab/results/benchmark.txt`](../../lab/results/benchmark.txt) (`compact_threshold_tokens=600`, `compact_keep_messages=4`).

**Standard** — 10 conversation, 101 lượt, 14 câu recall

| Agent    | Agent tokens only | Prompt tokens processed | Cross-session recall | Response quality | Memory growth (bytes) | Compactions |
| -------- | ----------------- | ----------------------- | -------------------- | ---------------- | --------------------- | ----------- |
| Baseline | 2313              | 10104                   | 0.000                | 1.00             | 0                     | 0           |
| Advanced | 2429              | 18461                   | 1.000                | 4.93             | 445                   | 0           |

**Long-Context Stress** — 1 conversation, 16 lượt, 3 câu recall

| Agent    | Agent tokens only | Prompt tokens processed | Cross-session recall | Response quality | Memory growth (bytes) | Compactions |
| -------- | ----------------- | ----------------------- | -------------------- | ---------------- | --------------------- | ----------- |
| Baseline | 2634              | 21709                   | 0.000                | 1.00             | 0                     | 0           |
| Advanced | 2734              | 9002                    | 1.000                | 4.67             | 401                   | 10          |

**Cách đo.**

- *Recall*: chuẩn hoá NFC + `casefold()` cả câu trả lời lẫn chuỗi kỳ vọng; đủ mọi chuỗi = 1, một phần = 0.5, không có = 0, `expected` rỗng = 0. Điểm suite là trung bình các câu.
- *Response quality (0–5), heuristic do mình định nghĩa*:
  `quality = 3 × recall_points + 1[1 ≤ số từ ≤ 60] + 1[không chứa "chưa có thông tin"/"không biết"/"không nhớ"/"chưa rõ"]`, câu rỗng = 0.
  Đây **không** phải đánh giá ngữ nghĩa: nó không phát hiện fact cũ sai lẫn trong câu trả lời, không chấm độ tự nhiên hay việc tuân thủ style (bullet, ví dụ).
- *Agent tokens only*: Σ `estimate(user) + estimate(assistant)` của mọi lượt, gồm cả lượt recall.
- *Prompt tokens processed*: Σ context thực dùng ở mọi lượt (Baseline: toàn bộ lịch sử thread; Advanced: `User.md` + summary + recent), gồm cả lượt recall.
- *Memory growth*: Σ kích thước `User.md` của các user trong suite, sau trừ trước. Baseline luôn 0.
- *Compactions*: Σ số lần nén trên mọi training thread và recall thread.

**Giao thức.** `run_suite` tạo `tempfile.TemporaryDirectory` riêng cho từng (suite, agent) và `dataclasses.replace(config, state_dir=tmp)`, nên mỗi lần chạy bắt đầu sạch và không động vào `state/` thật. Mỗi conversation được nạp vào training thread riêng; ngay sau đó mỗi câu recall dùng một thread mới chưa có message. Hồ sơ được giữ qua các conversation trong cùng suite. `expected_contains` chỉ đi vào `recall_points`/`heuristic_quality`, không bao giờ vào agent; test spy `test_benchmark_protocol_uses_fresh_recall_and_counts_all_threads` kiểm tra đúng thứ tự gọi và các tổng.

**Đối chiếu hai lần chạy.** Chạy `python lab/src/benchmark.py` lần hai và so với `benchmark.txt` bằng `cmp`: giống nhau từng byte. Offline hoàn toàn xác định, không phụ thuộc state cũ.

## Phân tích và test CP5

**Recall qua instance mới.** Advanced đạt recall 1.000 ở cả hai suite vì câu trả lời đọc từ `User.md` trên đĩa, không từ RAM; test `test_advanced_recalls_after_instance_restart` và `test_cross_session_recall` tạo instance mới rồi hỏi ở thread mới. Baseline đạt 0.000 đúng như thiết kế: câu recall luôn ở thread mới nên nó không có lịch sử nào, và trả lời "Mình chưa có thông tin về ...". Quality 1.00 của Baseline chỉ đến từ điểm "gọn".

**Vì sao Advanced tốn prompt hơn ở hội thoại ngắn (Standard: 18461 vs 10104, ≈1.8×).** Mỗi conversation chỉ ~10 lượt ngắn, tổng lịch sử không vượt 600 token nên compact không kích hoạt lần nào (0 compactions). Advanced vẫn phải mang `User.md` (khoảng 100 token ở cuối suite) vào *mọi* lượt, kể cả lượt "Đã ghi nhận". Với hội thoại ngắn, persistent memory là chi phí cố định cộng thêm; lợi ích là recall từ 0 lên 1. Agent tokens của Advanced cũng cao hơn một chút (2429 vs 2313) vì câu trả lời recall có nội dung, dài hơn câu "chưa có thông tin".

**Compact ở thread dài (Stress: 9002 vs 21709, giảm ≈59%).** Mỗi lượt stress dài vài trăm token. Baseline xử lý lại toàn bộ lịch sử ở mỗi lượt nên prompt tăng xấp xỉ bậc hai theo số lượt. Advanced nén 10 lần, mỗi lượt chỉ mang `User.md` + summary có giới hạn + 4 message gần nhất, nên prompt tăng gần tuyến tính, mà recall vẫn 1.000. Test `test_compact_reduces_prompt_load_on_long_thread` (cả autograder và test cá nhân) kiểm tra điều này, và test cá nhân còn kiểm tra rằng sau khi nén agent vẫn trả lời đúng tên nói ở lượt đầu.

**Memory growth.** 445 byte (Standard) và 401 byte (Stress) là chi phí thật: file này được đọc vào prompt ở mọi lượt. Trần cho field tích luỹ giữ file ổn định, nhưng `response_style` vẫn gộp 3 câu mô tả gần giống nhau, dư thừa so với một câu chuẩn hoá.

**Fact sai, summary mất thông tin và giới hạn so khớp chuỗi.**

- Trích fact bằng rule nên có nhiễu: ở bộ Stress, `interests` còn dính mẩu "tin này" từ một câu "mình quan tâm tin này". Mẩu này không ảnh hưởng câu recall nhưng là fact rác trong hồ sơ.
- Rule địa danh chỉ nhận địa danh trong `KNOWN_LOCATIONS`; chức danh chỉ nhận tiếng Anh (`... engineer`). "Mình làm kế toán" sẽ không được nhớ.
- Summary chỉ giữ 12 từ đầu của 6 lượt user gần nhất; chi tiết dài (số liệu trong bốn mẩu tin của bộ stress) bị mất. Fact quan trọng vẫn an toàn vì nằm trong `Facts:` và `User.md`, nhưng câu hỏi về nội dung tin tức chi tiết sẽ không trả lời được.
- Recall so khớp chuỗi: câu trả lời liệt kê cả giá trị cũ lẫn mới vẫn có thể được điểm. Vì vậy test correction kiểm tra cả chuỗi **không được** xuất hiện ("cần thơ", "hải phòng"), và câu trả lời của mình chỉ nêu giá trị hiện tại.

**Bốn test cá nhân** ([`lab/tests/student/test_agents.py`](../../lab/tests/student/test_agents.py), log [`pytest-student.txt`](../../lab/results/pytest-student.txt): 23 passed):

1. `test_user_markdown_read_write_edit`: đọc user chưa có file, ghi/đọc lại qua instance mới, edit chỉ lần đầu (chuỗi "Cần Thơ" xuất hiện 2 lần), edit không thấy trả False và không đổi file, `file_size` = số byte UTF-8, correction ghi đè, user khác không bị ảnh hưởng.
2. `test_compact_trigger`: chưa vượt ngưỡng thì không nén; sau 12 lượt dài thì ≥ 2 lần nén, recent giữ nguyên văn đúng thứ tự, summary còn tên và nơi ở nói ở lượt đầu, summary < 1/3 phần lịch sử thay thế, thread khác độc lập.
3. `test_cross_session_recall`: tên/thành phố/nghề **ngoài dataset** (Hoàng Yến, Cần Thơ → Quy Nhơn, data engineer), có correction, nhiễu "Hải Phòng chỉ là nơi đi họp" và câu hỏi chứa địa danh cũ. Baseline nhớ cùng thread, quên thread mới, không có file. Advanced instance mới + thread mới trả lời đúng và **không** chứa Cần Thơ/Hải Phòng; user khác cùng tên thread không thấy hồ sơ.
4. `test_compact_reduces_prompt_load_on_long_thread`: 31 lượt; prompt Advanced < 1/2 Baseline, có nén, và vẫn nhớ tên sau nén.

Ca bổ sung ngoài dataset: correction nghề ("data analyst" → "ML engineer"), "từ Hà Nội sang Đà Lạt", "dù trước đó có nhắc Vinh", câu đùa "Product designer", câu hỏi/giả định/đi họp/công tác không được lưu, input NFD, 7 user ID không an toàn và hai ID chỉ khác hoa/thường.

**Kiểm tra test bắt được lỗi (mutation check).** Mình cố ý làm hỏng code rồi chạy test cá nhân:

| Lỗi cố ý                                                | Kết quả                                                       |
| ---------------------------------------------------------- | --------------------------------------------------------------- |
| `edit_text` thay mọi lần xuất hiện                   | `test_user_markdown_read_write_edit` FAIL                     |
| summary không kế thừa summary trước                   | `test_compact_trigger` FAIL                                   |
| bỏ kiểm tra hậu tố nhiễu ("X chỉ là nơi đi họp") | lúc đầu **vẫn pass**, sau khi bổ sung 2 ca thì FAIL |

**Lỗi đã tìm và sửa.**

- *Test cá nhân bỏ sót luật nhiễu.* Mutation thứ ba ở trên ban đầu không làm test nào fail: các câu nhiễu mình viết không có từ cư trú ("ở"/"sống") nên luật hậu tố không bao giờ được chạy tới. Mình thêm "Hải Phòng chỉ là nơi đi họp, mình không sống ở đó." và "Mình ở Bắc Ninh để họp hai ngày."; chạy lại mutation thì 2 ca này fail, khôi phục code thì 23/23 pass.
- *Không nhận ra câu hỏi nơi ở.* `test_advanced_recalls_after_instance_restart` fail với câu trả lời `"tên: lan anh."`: câu "Tên mình và nơi mình đang sống là gì?" không khớp mẫu chủ đề nơi ở. Mình mở rộng mẫu sang `sống` đứng riêng hoặc `ở` + tên riêng viết hoa (phần chữ hoa phân biệt hoa thường để "ở lại" không bị nhận nhầm); test pass và kiểm tra lại đủ 17 câu recall của hai dataset.
- *Chức danh dính từ đứng trước.* Khi chạy thử trên dataset, hồ sơ ghi `profession: sang MLOps engineer` từ câu "giờ chuyển sang MLOps engineer". Mình thêm bước bỏ các từ dẫn (`sang`, `làm`, `là`...) trước chức danh; trace lại thì ra `MLOps engineer`.

## Bonus và tự đánh giá

Không thực hiện bonus (B1 confidence threshold, B2 memory decay, B3 live mode): `0/10`.

| Mã | Tiêu chí                       |         Tự chấm | Ghi chú                                                           |
| --- | -------------------------------- | ----------------: | ------------------------------------------------------------------ |
| C1  | Estimator                        |               5/5 | dùng chung mọi nơi                                              |
| C2  | CRUD + đường dẫn             |             10/10 | chuẩn hoá ID + kiểm tra resolve, không lẫn hoa/thường       |
| C3  | Compact                          |             15/15 | kế thừa summary, summary có trần, giảm ≈59% prompt ở stress |
| C4  | Baseline + counter               |             10/10 |                                                                    |
| C5  | Persistent recall                |             15/15 | đọc từ đĩa sau instance mới                                  |
| C6  | Correction / nhiễu / tách user |             10/10 | trích fact bằng rule, giới hạn nêu ở trên                   |
| C7  | Định nghĩa chỉ số           |             10/10 |                                                                    |
| C8  | Giao thức benchmark             |             10/10 | hai lần chạy giống từng byte                                   |
| C9  | Test cá nhân                   |               5/5 | có mutation check                                                 |
| C10 | Báo cáo + bằng chứng         |             10/10 |                                                                    |
|     | **Tổng bắt buộc**       | **100/100** | Bonus: 0/10                                                        |

Phần còn thiếu/yếu: trích fact dựa vào rule tiếng Việt cho một số cách nói phổ biến, sẽ bỏ sót cách diễn đạt lạ và địa danh ngoài danh sách; `interests` còn một mục nhiễu; quality là heuristic.

## AI, tài liệu tham khảo và khó khăn

- **Công cụ AI:** Claude Code (Claude Opus 5.5) trong VS Code hỗ trợ viết phần lớn code của `memory_store.py`, `agent_baseline.py`, `agent_advanced.py`, `benchmark.py`, test cá nhân và bản nháp báo cáo này theo từng checkpoint.
- **Cách mình kiểm chứng:** chạy autograder theo từng nhóm `cp1` → `cp4`; trace hồ sơ `User.md` sau từng conversation của cả hai dataset; chạy thử 17 câu recall và xem từng câu trả lời; mutation check cho test cá nhân; chạy benchmark hai lần và so từng byte; `check_frozen.py` báo `FROZEN OK: 39/39` (không sửa file khoá).
- **Tài liệu:** `docs/contracts.md`, `docs/CHECKPOINTS.md`, `docs/student_guide.md`, `docs/RUBRIC.md`, `docs/SUBMISSION.md` và helper `lab/src/vi_text.py` của đề. Không dùng nguồn ngoài.
- **Khó khăn và quyết định tự giải thích được:**
  - Phân biệt "nơi ở" với "nơi đi họp" chỉ bằng rule: mình chọn xét mệnh đề quanh từng địa danh và lấy địa danh cuối cùng không bị phủ định, thay vì lấy địa danh đầu tiên.
  - Summary phải vừa ngắn vừa không làm mất fact cũ: tách thành `Facts:` (gộp theo correction) và `Earlier context:` có trần.
  - Advanced tốn prompt hơn ở dữ liệu ngắn: mình giữ nguyên kết quả và giải thích như một trade-off, không chỉnh ngưỡng để làm đẹp bảng.
