# Báo cáo cá nhân — Day18 Track3: Memory Systems for AI Agent

## Thông tin và cách tái hiện

- Họ và tên: Thân Đức Trung
- MSSV: 2A202603449
- Link repo: https://github.com/DucTrung611/K5-L3A-Track3-Day18-ThanDucTrung-2A202603449-MemorySystems4Agent
- Commit code đã chạy: `eat: implement advanced and baseline memory agents with benchmarking tools`
- Môi trường: Windows 11 Pro, Python 3.11.5, venv `.venv` chỉ cài `lab/config/requirements.txt` (pytest 8.4.2, python-dotenv 1.0.1, tabulate 0.9.0); không API key, không mạng.
- Lệnh (từ root, Git Bash, `set -o pipefail`, `PYTHONIOENCODING=utf-8`):

```bash
python -m pip install -r lab/config/requirements.txt
python lab/tools/check_frozen.py                                   # FROZEN OK: 39/39
python lab/tools/test_lab.py lab/tests/autograder -q | tee lab/results/pytest-core.txt     # 27 passed
python lab/tools/test_lab.py lab/tests/student -q   | tee lab/results/pytest-student.txt  # 4 passed
python lab/src/benchmark.py                          | tee lab/results/benchmark.txt
python lab/tools/test_lab.py -q                                                           # 51 passed
```

## Thiết kế CP1–CP3

**Ba lớp memory tách biệt**

| Lớp | Nơi lưu | Vòng đời | Dùng bởi |
|---|---|---|---|
| Short-term (recent) | `CompactMemoryManager.state[thread]["messages"]` (RAM) | Một thread | Advanced; Baseline có `SessionState.messages` riêng |
| Persistent profile | `state_dir/profiles/<user>/User.md` (đĩa) | Qua mọi thread và mọi instance | Chỉ Advanced |
| Compact summary | `state[thread]["summary"]` (RAM) | Một thread, thay cho phần lịch sử cũ | Chỉ Advanced |

**Estimator** (`estimate_tokens`): `ceil(len(text.strip()) / 4)`, chuỗi rỗng/khoảng trắng = 0. Cả hai agent và benchmark cùng import một hàm này.

**Hồ sơ `User.md`** (`UserProfileStore`, `parse_profile`, `render_profile`, `merge_profile`, `upsert_facts`): markdown dạng `- key: value` với key thuộc `PROFILE_FIELDS`. `parse_profile` bỏ qua mọi dòng khác nên file có thể chứa ghi chú tự do. `upsert_facts` sửa dòng đã có bằng `edit_text` (thay đúng một lần) và nối field mới vào cuối, nhờ vậy không ghi đè nội dung không thuộc schema.
- Field đơn trị (`name`, `location`, `profession`, `favorite_*`, `pet`): giá trị mới **ghi đè**. Đây chính là cơ chế correction.
- Field đa trị (`response_style`, `interests`): **hợp nhất** không trùng, để câu "giữ câu trả lời gọn" không xóa mất "ngắn gọn" đã học trước đó.

**Bảo vệ đường dẫn** (`path_for`): chỉ chấp nhận ID `[A-Za-z0-9_-]{1,64}`, từ chối tên thiết bị Windows (`nul`, `con`, …), sau đó kiểm tra thêm `resolve().is_relative_to(root)`; vi phạm thì `ValueError`. Vì ổ đĩa Windows không phân biệt hoa/thường, ID có chữ hoa được map sang `<lowercase>.<sha256[:10]>`. Dấu `.` không hợp lệ trong ID nên `TranBao` và `tranbao` không thể dùng chung file.

**Trích fact** (`extract_profile_updates`). Pipeline xử lý theo từng câu (`split_sentences`):
1. Bỏ câu hỏi (`?` hoặc đuôi hỏi như "là gì.", "không.") và câu yêu cầu nhắc lại ("nhắc lại giúp mình…", kể cả khi nằm sau dấu phẩy). Câu "Nhắc lại lần cuối cho chắc: …" vẫn được giữ vì nó là lời khẳng định.
2. Câu điều kiện ("Nếu…", "Lát nữa…") chỉ được dùng để lấy preference style, không dùng cho nơi ở/nghề.
3. **Nơi ở** (`_extract_location`): với mỗi địa danh tìm bằng `find_known_locations`, xét tối đa 4 từ đứng trước trong cùng mệnh đề. Từ liền trước phải là cue cư trú (`ở`, `tại`, `sang`, `về`, `là` + "ở/sống"). Địa danh bị loại nếu cửa sổ chứa phủ định hoặc nhiễu (`không`, `từ`, `nhắc`, `nói`, `quê`, `công tác`, `họp`, …), hoặc nếu phần sau chứa `chỉ là`, `họp`, `không phải nơi`. Lấy địa danh hợp lệ cuối cùng.
4. **Nghề** (`_extract_profession`): bắt cụm tiếng Anh `… engineer/manager/developer/scientist/…`. Cụm bị loại nếu đứng sau `không còn`, `từ`, `đồng nghiệp`, `đừng nói`, hoặc đứng trước `chỉ là`, `đùa`, `nữa`. Trong câu có chữ "đùa", chỉ nhận vai trò đứng sau "vẫn".
5. Tên, đồ uống, món ăn, thú cưng: regex theo mẫu khẳng định ("tên là", "đồ uống yêu thích là", "nuôi …"). Style và interests: gom từ khóa.

**Compact** (`CompactMemoryManager.append`, `summarize_messages`). Khi `summary + messages > threshold_tokens` và số message vượt `keep_messages`, phần cũ được nén và counter của **thread đó** tăng 1. Summary có hai phần:
- `Facts:` chứa fact trích từ message user. Summary cũ được đưa vào lần nén sau như một message `role="summary"` rồi merge, nên fact kế thừa qua nhiều lần nén.
- `Earlier:` chứa tối đa 6 snippet ngắn (câu đầu tiên, ≤ 80 ký tự). Các câu xác nhận "Đã ghi nhận" bị bỏ.

Kích thước summary vì vậy bị chặn (~150 token) bất kể thread dài bao nhiêu. Recent messages được giữ nguyên văn và đúng thứ tự.

**Agent**
- `BaselineAgent._reply_offline`: lịch sử nguyên văn theo thread. Prompt = tổng token mọi message của thread, trong đó message hiện tại được tính một lần. Để trả lời, agent trích fact **chỉ từ lịch sử thread hiện tại**. Không tạo `User.md`.
- `AdvancedAgent._reply_offline`: theo đúng thứ tự trích fact → `upsert_facts` → append user → đo prompt (`User.md` toàn văn + summary + recent) → sinh response → append assistant → cộng counter. Response đọc lại `User.md` **từ đĩa** ở mỗi lượt, nên instance mới vẫn nhớ.
- `compose_offline_response` (dùng chung cho cả hai agent): nhận diện field được hỏi bằng từ khóa và chỉ nêu **giá trị hiện tại**, không bao giờ lặp lại câu của user. Nhờ vậy Baseline không "ăn" điểm recall từ câu hỏi có chứa "DũngCT", và Advanced không liệt kê nơi ở/nghề cũ.

## Hai bảng benchmark CP4

Nguồn: [`lab/results/benchmark.txt`](../../lab/results/benchmark.txt). Config mặc định: `compact_threshold_tokens=600`, `compact_keep_messages=4`.

**Standard** — 10 conversation, 101 lượt, 14 câu recall

| Agent    | Agent tokens only | Prompt tokens processed | Cross-session recall | Response quality | Memory growth (bytes) | Compactions |
|----------|------:|------:|------:|-----:|----:|--:|
| Baseline | 2408 | 10739 | 0.000 | 1.00 | 0   | 0 |
| Advanced | 2452 | 18235 | 1.000 | 5.00 | 340 | 0 |

**Long-Context Stress** — 1 conversation, 16 lượt, 3 câu recall

| Agent    | Agent tokens only | Prompt tokens processed | Cross-session recall | Response quality | Memory growth (bytes) | Compactions |
|----------|------:|------:|------:|-----:|----:|--:|
| Baseline | 2605 | 21719 | 0.000 | 1.00 | 0   | 0 |
| Advanced | 2637 |  8595 | 1.000 | 5.00 | 238 | 9 |

**Định nghĩa phép đo**
- *Recall*: chuẩn hóa NFC + `casefold()` cho cả answer và expected. Đủ mọi chuỗi = 1, một phần = 0.5, không có hoặc expected rỗng = 0. Điểm của suite là trung bình theo câu.
- *Quality (0–5)* = `3·coverage + 1·concise + 1·confident`. Trong đó coverage là tỉ lệ chuỗi kỳ vọng xuất hiện; concise = 1 nếu answer dài 10–400 ký tự; confident = 1 nếu answer không chứa "chưa có thông tin", "chưa đủ thông tin", "không biết", "không nhớ". Answer rỗng = 0. Đây là heuristic chuỗi, **không phải đánh giá ngữ nghĩa của model**. Heuristic còn thiên vị định dạng câu trả lời của chính agent nên Advanced đạt trần 5.00; con số này chỉ nói answer "đủ chuỗi, ngắn, không né", không nói nó hay.
- *Agent tokens only*: tổng `estimate(user) + estimate(response)` của mọi lượt, gồm cả lượt recall.
- *Prompt tokens processed*: tổng context thực dùng ở từng lượt. Baseline tính toàn bộ lịch sử thread; Advanced tính `User.md` + summary + recent. Message hiện tại chỉ tính một lần.
- *Compactions*: tổng `compaction_count` của mọi thread training và recall.
- *Memory growth*: Σ(size sau − size trước) của mọi user trong suite.
- *Giao thức*: conversation đi đúng thứ tự file, mỗi conversation dùng một training thread `"<id>::train"`. Ngay sau đó, mỗi câu recall dùng một thread mới `"<id>::recall::<i>"`. Agent chỉ nhận `question`; `expected_contains` chỉ đi vào hàm chấm. Mỗi suite × agent dùng một `TemporaryDirectory` riêng (qua `dataclasses.replace(config, state_dir=…)`) và tự xóa khi xong. Hồ sơ được giữ qua các conversation trong cùng suite.
- *Lặp lại*: đã chạy benchmark 2 lần liên tiếp và so bằng `diff`: output giống hệt từng byte.

## Phân tích và test CP5

**Recall qua instance mới.** Baseline đạt 0 ở cả hai suite vì mỗi câu recall nằm trong thread mới, nơi nó không có gì để đọc. Advanced đạt 1.0 vì fact nằm trong `User.md` trên đĩa. Ở Stress, correction Huế → Đà Nẵng được áp dụng, còn các nhiễu "Hà Nội chỉ là nơi đi họp" và "product manager chỉ là câu đùa" bị bỏ. Hồ sơ cuối cùng: `location: Đà Nẵng`, `profession: MLOps engineer`.

**Vì sao Advanced tốn prompt hơn ở Standard (18235 so với 10739, +70%).** Mỗi thread Standard chỉ có 10–11 lượt ngắn, khoảng 20 message và dưới 600 token, nên **không lần nào chạm ngưỡng compact**. Vì vậy Advanced cũng mang gần như toàn bộ lịch sử thread như Baseline, **cộng thêm** `User.md` (tới 340 byte) ở mỗi lượt trong 115 lượt. Chênh lệch 7496 token, tức khoảng 65 token mỗi lượt, chính là chi phí của lớp persistent. Đổi lại, recall tăng từ 0 lên 1. Với hội thoại ngắn, persistent memory là chi phí cố định chưa được bù.

**Compact ở thread dài (Stress).** Mỗi lượt Stress dài khoảng 150–300 token. Prompt của Baseline tăng tuyến tính theo lượt nên tổng tăng gần bậc hai (21719). Advanced nén 9 lần; mỗi lượt chỉ mang summary (~150 token) + 4 recent + profile, nên tổng giảm còn 8595 (−60%). *Agent tokens only* gần bằng nhau ở cả hai agent: compact không làm giảm token của hội thoại, chỉ giảm phần lịch sử phải xử lý lặp lại. Đây là khác biệt giữa token hội thoại và token prompt.

**Memory growth.** Hồ sơ tăng 340 byte ở Standard và 238 byte ở Stress. Field đơn trị bị ghi đè nên không phình theo số correction, nhưng field đa trị (`response_style`) chỉ tăng chứ không giảm. Vì profile được tính vào prompt ở **mọi** lượt, mỗi byte thêm vào là chi phí lặp lại.

**Rủi ro và giới hạn**
- *Fact sai bị ghi bền vững*: extractor là rule-based. Một câu bị hiểu sai (ví dụ cue cư trú dùng theo nghĩa khác) sẽ ghi đè fact đúng và tồn tại qua mọi phiên. Hiện chưa có confidence threshold hay cơ chế hỏi lại.
- *Summary mất thông tin*: phần `Earlier:` chỉ giữ câu đầu ≤ 80 ký tự của 6 message gần nhất. Nội dung tin tức dài ở Stress (Artemis III, X-59, WMO, BC energy) gần như bị mất khi nén; chỉ các fact trong schema là được bảo toàn. Test prompt-load chứng minh nén có giảm context, không chứng minh summary đủ thông tin.
- *Danh sách địa danh cố định*: nơi ở chỉ nhận địa danh trong `KNOWN_LOCATIONS`; nghề chỉ nhận cụm tiếng Anh kết thúc bằng engineer/manager/….
- *So khớp chuỗi*: một answer chứa cả giá trị cũ lẫn mới vẫn được điểm recall. Agent của tôi tránh lỗi này bằng thiết kế (chỉ nêu giá trị hiện tại), nhưng hàm chấm không phát hiện được. Substring ngắn như "AI" cũng có thể khớp nhầm trong từ khác.
- *Offline là mô phỏng*: token là ước lượng `len/4`, không phải hóa đơn API; response là template, không phải LLM.

**Bốn test cá nhân** ([`lab/tests/student/test_agents.py`](../../lab/tests/student/test_agents.py), log [`pytest-student.txt`](../../lab/results/pytest-student.txt): 4 passed). Tất cả dùng dữ liệu **ngoài dataset** (Hoàng Mai, Trần Bảo, Cần Thơ, Vũng Tàu, data engineer) và `tmp_path`:
1. `test_user_markdown_read_write_edit`: đọc user chưa có (rỗng, size 0); edit chỉ thay lần đầu; edit chuỗi không có trả `False` và file không đổi; size đúng số byte UTF-8; user khác không bị ảnh hưởng; instance mới đọc lại được; `upsert_facts` ghi đè; `TranBao` ≠ `tranbao`; 6 ID không an toàn bị `ValueError`.
2. `test_compact_trigger`: chưa vượt ngưỡng thì chưa nén; sau thread dài, recent giữ nguyên văn và đúng thứ tự (user + assistant); nén ≥ 2 lần mà tên và nơi ở từ message đầu vẫn còn trong summary; summary nhỏ hơn 1/4 phần lịch sử bị thay thế; thread khác độc lập.
3. `test_cross_session_recall`: Baseline nhớ trong thread cũ, quên ở thread mới, không tạo `User.md`. Advanced chạy instance mới + thread mới trả lời đúng tên, nơi ở sau correction và nghề. Answer không được chứa nơi ở cũ, nơi đi họp, nghề trong câu đùa hay fact của user khác.
4. `test_compact_reduces_prompt_load_on_long_thread`: 31 lượt dài; Advanced có compaction, prompt nhỏ hơn 1/3 của Baseline, và sau khi nén vẫn trả lời được tên đã nói ở lượt đầu.

*Kiểm tra test có bắt lỗi thật:* tôi cố ý gài 3 lỗi rồi chạy lại test cá nhân, sau đó khôi phục code. (a) Baseline dùng chung một session cho mọi thread: 2 test fail. (b) Advanced không đọc `User.md`: 1 test fail. (c) Summary bỏ fact của summary cũ khi nén lại: 1 test fail.

**Lỗi đã gặp và cách sửa.** Lần chạy benchmark đầu, Advanced ở Stress chỉ đạt recall **0.667**. In profile, summary và response ra thì thấy câu *"Sang thread mới rồi, nhắc lại giúp mình tên, …"* được trả lời "Đã ghi nhận." Nguyên nhân: regex nhận diện yêu cầu nhắc lại neo ở **đầu câu** (`^nhắc lại…`), nên câu bắt đầu bằng "Sang thread mới rồi," bị coi là lời khẳng định. Tôi sửa `_RECALL_REQUEST` để chấp nhận yêu cầu ở đầu một mệnh đề (sau `,` `:` `;`), đồng thời giữ ngoại lệ "Nhắc lại lần cuối cho chắc: …" (lời khẳng định fact). Chạy lại thì recall Stress đạt **1.000**, toàn bộ autograder vẫn 27/27. Một lỗi khác phát hiện khi thử extractor: regex nghề bắt nhầm cụm *"sang MLOps engineer"* vì "sang" là từ ASCII. Tôi sửa bằng negative lookahead loại các từ tiếng Việt không dấu thường gặp (`sang`, `cho`, `con`, …).

## Bonus và tự đánh giá

Bonus: **không thực hiện** (B1, B2, B3 = 0). Field `confidence_threshold` trong config chưa được dùng; `_maybe_build_langchain_agent` vẫn để `NotImplementedError`.

| Mã | Tự chấm | Ghi chú |
|---|---:|---|
| C1 | 5/5 | Một estimator dùng chung, test `cp1` pass |
| C2 | 10/10 | CRUD, edit một lần, chặn path traversal, tách hoa/thường |
| C3 | 15/15 | Recent nguyên văn, summary kế thừa fact, counter theo thread, Stress −60% prompt |
| C4 | 10/10 | Nhớ cùng thread, quên thread mới, không có `User.md` |
| C5 | 15/15 | Đọc lại từ đĩa sau khi restart; prompt gồm profile + summary + recent |
| C6 | 9/10 | Correction và nhiễu pass trên dataset và ca ngoài dataset; extractor rule-based có thể sai với cách nói lạ |
| C7 | 10/10 | Recall 0/0.5/1, quality 0–5 có công thức, đủ 6 cột |
| C8 | 10/10 | Test spy pass; recall ngay sau từng conversation, thread mới riêng; state tạm; 2 lần chạy giống nhau |
| C9 | 5/5 | 4 test có assertion thật và bắt được 3 lỗi cố ý |
| C10 | 9/10 | Đủ mục; commit hash điền sau khi commit |
| **Tổng** | **98/100** | Bonus 0/10 |

## AI, tài liệu tham khảo và khó khăn

- **Công cụ AI**: Claude Code (Anthropic), dùng để đọc đề và lập kế hoạch ([`PLAN.md`](../../PLAN.md)), gợi ý và viết code cho 4 module, test cá nhân và bản nháp báo cáo này.
- **Cách tự kiểm chứng**: chạy từng nhóm test `cp1` → `cp4`; in hồ sơ `User.md`, summary và response cho từng câu recall của Stress; thử extractor trên từng lượt của cả hai dataset và trên các câu tự viết ngoài dataset; gài 3 lỗi cố ý để xác nhận test cá nhân bắt được; chạy benchmark 2 lần và `diff`; chạy `check_frozen` để chắc chắn không sửa file khóa.
- **Tài liệu**: `docs/contracts.md`, `docs/student_guide.md`, `docs/RUBRIC.md`, helper `lab/src/vi_text.py`.
- **Khó khăn**: phân biệt nơi ở thật với nhiễu trong câu tiếng Việt dài có nhiều địa danh (ví dụ "Lúc đầu mình nói hiện ở Huế, nhưng thực ra … đang làm việc ở Đà Nẵng"). Tôi chọn cách xét cửa sổ vài từ quanh địa danh thay vì regex cho từng câu, và chấp nhận đánh đổi rằng cách này vẫn phụ thuộc danh sách cue/phủ định viết tay.
