# Báo cáo cá nhân — Day18 Track3: Memory Systems for AI Agent

## Thông tin và cách tái hiện

- Họ và tên: Thân Đức Trung
- MSSV: 2A202603449
- Link repo: https://github.com/DucTrung611/K5-L3A-Track3-Day18-ThanDucTrung-2A202603449-MemorySystems4Agent
- Commit code đã chạy: core `95f8fa7`; bonus `c668cde` (log trong `lab/results/` sinh từ code của commit này)
- Môi trường: Windows 11 Pro, Python 3.11.5, venv `.venv` chỉ cài `lab/config/requirements.txt` (pytest 8.4.2, python-dotenv 1.0.1, tabulate 0.9.0); không API key, không mạng.
- Lệnh (từ root, Git Bash, `set -o pipefail`, `PYTHONIOENCODING=utf-8`):

```bash
python -m pip install -r lab/config/requirements.txt
python lab/tools/check_frozen.py                                   # FROZEN OK: 39/39
python lab/tools/test_lab.py lab/tests/autograder -q | tee lab/results/pytest-core.txt     # 27 passed
python lab/tools/test_lab.py lab/tests/student -q   | tee lab/results/pytest-student.txt  # 15 passed (4 core + 11 bonus)
python lab/src/benchmark.py                          | tee lab/results/benchmark.txt
python lab/src/benchmark.py --bonus-demo             | tee lab/results/bonus-demo.txt     # B1/B2 trước-sau
python lab/tools/test_lab.py -q                                                           # 62 passed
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
- *Fact sai bị ghi bền vững*: extractor là rule-based. Một câu bị hiểu sai (ví dụ cue cư trú dùng theo nghĩa khác) sẽ ghi đè fact đúng và tồn tại qua mọi phiên. Confidence threshold (B1) chỉ chặn được fact có từ rào đón; một câu khẳng định bị hiểu sai vẫn được ghi, và chưa có cơ chế hỏi lại người dùng.
- *Summary mất thông tin*: phần `Earlier:` chỉ giữ câu đầu ≤ 80 ký tự của 6 message gần nhất. Nội dung tin tức dài ở Stress (Artemis III, X-59, WMO, BC energy) gần như bị mất khi nén; chỉ các fact trong schema là được bảo toàn. Test prompt-load chứng minh nén có giảm context, không chứng minh summary đủ thông tin.
- *Danh sách địa danh cố định*: nơi ở chỉ nhận địa danh trong `KNOWN_LOCATIONS`; nghề chỉ nhận cụm tiếng Anh kết thúc bằng engineer/manager/….
- *So khớp chuỗi*: một answer chứa cả giá trị cũ lẫn mới vẫn được điểm recall. Agent của tôi tránh lỗi này bằng thiết kế (chỉ nêu giá trị hiện tại), nhưng hàm chấm không phát hiện được. Substring ngắn như "AI" cũng có thể khớp nhầm trong từ khác.
- *Offline là mô phỏng*: token là ước lượng `len/4`, không phải hóa đơn API; response là template, không phải LLM.

**Bốn test cá nhân** ([`lab/tests/student/test_agents.py`](../../lab/tests/student/test_agents.py), log [`pytest-student.txt`](../../lab/results/pytest-student.txt): 15 passed, gồm 4 test này và 11 test bonus trong [`test_bonus.py`](../../lab/tests/student/test_bonus.py)). Tất cả dùng dữ liệu **ngoài dataset** (Hoàng Mai, Trần Bảo, Cần Thơ, Vũng Tàu, data engineer) và `tmp_path`:
1. `test_user_markdown_read_write_edit`: đọc user chưa có (rỗng, size 0); edit chỉ thay lần đầu; edit chuỗi không có trả `False` và file không đổi; size đúng số byte UTF-8; user khác không bị ảnh hưởng; instance mới đọc lại được; `upsert_facts` ghi đè; `TranBao` ≠ `tranbao`; 6 ID không an toàn bị `ValueError`.
2. `test_compact_trigger`: chưa vượt ngưỡng thì chưa nén; sau thread dài, recent giữ nguyên văn và đúng thứ tự (user + assistant); nén ≥ 2 lần mà tên và nơi ở từ message đầu vẫn còn trong summary; summary nhỏ hơn 1/4 phần lịch sử bị thay thế; thread khác độc lập.
3. `test_cross_session_recall`: Baseline nhớ trong thread cũ, quên ở thread mới, không tạo `User.md`. Advanced chạy instance mới + thread mới trả lời đúng tên, nơi ở sau correction và nghề. Answer không được chứa nơi ở cũ, nơi đi họp, nghề trong câu đùa hay fact của user khác.
4. `test_compact_reduces_prompt_load_on_long_thread`: 31 lượt dài; Advanced có compaction, prompt nhỏ hơn 1/3 của Baseline, và sau khi nén vẫn trả lời được tên đã nói ở lượt đầu.

*Kiểm tra test có bắt lỗi thật:* tôi cố ý gài 3 lỗi rồi chạy lại test cá nhân, sau đó khôi phục code. (a) Baseline dùng chung một session cho mọi thread: 2 test fail. (b) Advanced không đọc `User.md`: 1 test fail. (c) Summary bỏ fact của summary cũ khi nén lại: 1 test fail.

**Lỗi đã gặp và cách sửa.** Lần chạy benchmark đầu, Advanced ở Stress chỉ đạt recall **0.667**. In profile, summary và response ra thì thấy câu *"Sang thread mới rồi, nhắc lại giúp mình tên, …"* được trả lời "Đã ghi nhận." Nguyên nhân: regex nhận diện yêu cầu nhắc lại neo ở **đầu câu** (`^nhắc lại…`), nên câu bắt đầu bằng "Sang thread mới rồi," bị coi là lời khẳng định. Tôi sửa `_RECALL_REQUEST` để chấp nhận yêu cầu ở đầu một mệnh đề (sau `,` `:` `;`), đồng thời giữ ngoại lệ "Nhắc lại lần cuối cho chắc: …" (lời khẳng định fact). Chạy lại thì recall Stress đạt **1.000**, toàn bộ autograder vẫn 27/27. Một lỗi khác phát hiện khi thử extractor: regex nghề bắt nhầm cụm *"sang MLOps engineer"* vì "sang" là từ ASCII. Tôi sửa bằng negative lookahead loại các từ tiếng Việt không dấu thường gặp (`sang`, `cho`, `con`, …).

## Bonus và tự đánh giá

Bonus nằm riêng, không bù cho phần bắt buộc. Khi không bật bonus (ngưỡng mặc định 0.7, decay tắt, live tắt), bảng benchmark core **giống hệt từng byte** log trước khi làm bonus. Log trước/sau: [`lab/results/bonus-demo.txt`](../../lab/results/bonus-demo.txt). Test: [`lab/tests/student/test_bonus.py`](../../lab/tests/student/test_bonus.py) (11 test).

### B1 — Confidence threshold

**Thiết kế.** `extract_profile_candidates` trả `(field, value, confidence)` thay vì chỉ value. Confidence gốc khoảng 0.8–0.95 cho mẫu khẳng định; mẫu yếu ("thích uống X") là 0.75. Nếu câu có từ rào đón hoặc dự định (`có lẽ`, `hình như`, `sẽ`, `sắp`, `đang tính`, `có thể`, …), confidence nhân 0.5. Hai thành ngữ "khi có thể" và "nếu có thể" được loại trừ vì đó là cách nói lịch sự, không phải rào đón. `extract_profile_updates(message, min_confidence)` lọc trước rồi mới gộp. Cả hai agent dùng `config.confidence_threshold` (mặc định 0.7, đổi được qua `PROFILE_CONFIDENCE_THRESHOLD`). Ứng viên bị loại được trả về trong `reply()["rejected_low_confidence"]` để giải thích được.

**Đối chứng** (kịch bản ngoài dataset, hỏi ở thread mới):

| Ngưỡng | Câu trả lời sau "Có lẽ tháng sau mình sẽ chuyển về Đà Lạt", "Mình đang tính chuyển sang làm product manager", "Hình như mình thích uống trà đào" |
|---|---|
| 0.0 (trước) | Nơi ở: **Đà Lạt**; Nghề: **product manager**; Đồ uống: trà đào. Các dự định đã ghi đè fact thật (Cần Thơ, data engineer) |
| 0.7 (sau) | Nơi ở: **Cần Thơ**; Nghề: **data engineer**; chưa có thông tin về đồ uống. Bị loại: location 0.45, profession 0.45, favorite_drink 0.375 |

Sau khi người dùng xác nhận chắc chắn "Giờ mình đã chuyển về Đà Lạt rồi." (confidence 0.9), ngưỡng 0.7 vẫn cập nhật sang Đà Lạt, nghĩa là correction thật không bị chặn. Trên hai dataset cố định, ngưỡng 0 và 0.7 cho cùng recall (1.000), cùng memory growth và cùng prompt tokens: B1 không làm hỏng phần core.

**Lợi ích / rủi ro.** Chặn được "dự định" và "phỏng đoán" khỏi bị ghi thành fact hiện tại. Đổi lại, một fact thật nói kèm rào đón ("hình như mình thích trà đào") bị bỏ: recall thấp hơn để tránh nhớ sai. Danh sách từ rào đón là viết tay nên có thể bắt nhầm (đã gặp và sửa ca "khi có thể") hoặc bỏ sót.

### B2 — Memory decay có kiểm soát

**Thiết kế** (`DecayPolicy`, `UserProfileStore.touch_facts` / `apply_decay`). Mỗi user có thêm `memory_meta.json` chứa `hits` và `last_seen` cho từng field. Mỗi lần user nhắc lại một fact, `hits` tăng 1 và `last_seen` được đặt về hiện tại. Strength được tính là `0.5 ** (age / (half_life · hits))`; field có strength < `min_strength` (0.25) bị xóa khỏi `User.md` bằng `edit_text`. Nói cách khác, fact được nhắc `n` lần sống được `2·n·half_life` kể từ lần nhắc cuối. `name` được bảo vệ, và dòng ghi tay không có metadata thì không bao giờ tự quên. Decay **tắt mặc định**; bật bằng `PROFILE_DECAY_HALF_LIFE_DAYS`, hoặc gán `agent.decay_policy`. Thời gian lấy từ `agent.clock`, có thể tiêm vào nên test xác định được. Khi decay bật, kích thước `memory_meta.json` cũng được tính vào memory growth.

**Đối chứng** (half-life 7 ngày; ngày 0 dạy tên, nơi ở Cần Thơ, thú cưng mỗi thứ 1 lần, nghề 3 lần; hỏi ở ngày 20):

| Kịch bản | Bị quên ở ngày 20 | Câu trả lời |
|---|---|---|
| Không decay | – | Tên, Cần Thơ, data engineer, mèo tên Mướp |
| Decay | location, pet | Tên, data engineer; chưa có thông tin về nơi ở, thú cưng |
| Decay + nhắc lại nơi ở ngày 10 | pet | Tên, Cần Thơ, data engineer; chưa có thông tin về thú cưng |

Test kiểm tra thêm các mốc: ngày 13 thú cưng vẫn còn (strength 0.28), ngày 20 thì bị quên (0.14); nghề nhắc 3 lần vẫn còn (0.52).

**Tác động recall và nguy cơ.** Decay giữ `User.md` gọn, tức giảm prompt mỗi lượt, và loại dần preference cũ không còn nhắc tới. Nhưng bảng trên cho thấy đúng nguy cơ rubric nêu: **nơi ở và thú cưng vẫn đúng** nhưng bị quên chỉ vì người dùng không nhắc lại. Fact ổn định ít được nhắc (nơi ở, tên thú cưng) là nạn nhân chính. Vì vậy decay chỉ nên áp dụng cho field dễ thay đổi, hoặc nên đánh dấu "cần xác nhận lại" thay vì xóa hẳn. Ở bản này, chỉ lời nhắc của user mới gia hạn fact; câu hỏi recall thì không. Nếu benchmark dùng decay, recall sẽ phụ thuộc vào thời gian giả lập giữa các conversation.

### B3 — Live mode

**Thiết kế.** Khi `config.live_mode` (đặt `LLM_PROVIDER`, `LLM_MODEL`, API key, `LAB_FORCE_OFFLINE=0`) và agent không bị `force_offline`, `_maybe_build_langchain_agent` gọi `build_chat_model(config.model)`, hỗ trợ 6 provider. Memory **không** giao cho framework mà dùng đúng ba lớp của bài:
- Advanced gửi một dynamic system prompt (chỉ dẫn + `User.md` + summary), sau đó là recent messages của thread.
- Baseline gửi system prompt và toàn bộ lịch sử thread.

Nhờ vậy offline và live dùng cùng memory và cùng estimator; số token provider báo về (`usage_metadata`) được ghi riêng trong `live_usage`. Nếu gọi lỗi (mạng, quota, key), lượt đó rơi về trả lời offline với `mode="offline-fallback"`, và thông báo lỗi đã được thay API key bằng `***`. Core không cần key: test và benchmark luôn `force_offline=True`, và conftest chặn mạng.

**Đã kiểm chứng (không cần key).** 5 test dùng model giả, không gọi mạng:
- Advanced inject `User.md` và summary vào system prompt; instance mới vẫn nhớ.
- Prompt live được đếm bằng cùng estimator.
- Thread dài ở live vẫn được compact.
- Lỗi provider thì fallback và che secret.
- Baseline live không mang lịch sử sang thread mới và không tạo `User.md`.
- `force_offline` không bao giờ dựng model thật.

**Cách chạy so sánh offline/live** (môi trường riêng):

```bash
python -m venv .venv-live && .venv-live/Scripts/python -m pip install -r lab/config/requirements-live.txt
cp lab/config/env.example .env   # .env ở THƯ MỤC GỐC repo (config.py không đọc lab/config/.env); điền LLM_PROVIDER, LLM_MODEL, API key; đặt LAB_FORCE_OFFLINE=0 — KHÔNG commit .env
.venv-live/Scripts/python lab/src/benchmark.py --live stress | tee lab/results/live-compare.txt
```

Lệnh in provider và model (key chỉ hiện "set (redacted)"), bảng 6 chỉ số cho Baseline/Advanced × offline/live, số lần gọi, input/output token provider báo về và số lần fallback.

**Kết quả live** (1 lần chạy, `openai` / `gpt-4o-mini`, temperature 0, suite Stress; log [`lab/results/live-compare.txt`](../../lab/results/live-compare.txt), key đã che):

| Agent | Agent tokens only | Prompt tokens processed | Cross-session recall | Response quality | Memory growth (bytes) | Compactions |
|---|---:|---:|---:|---:|---:|---:|
| Baseline (offline) | 2605 | 21719 | 0.000 | 1.00 | 0 | 0 |
| Baseline (live) | 5184 | 40109 | 0.000 | 2.00 | 0 | 0 |
| Advanced (offline) | 2637 | 8595 | 1.000 | 5.00 | 238 | 9 |
| Advanced (live) | 4684 | 13214 | 1.000 | 5.00 | 238 | 28 |

| Agent (live) | Lượt gọi | Input token (provider) | Output token (provider) | Fallback |
|---|---:|---:|---:|---:|
| Baseline | 19 | 44 653 | 3 076 | 0 |
| Advanced | 19 | 15 767 | 2 783 | 0 |

**Nhận xét offline và live**
- **Recall không đổi:** Advanced vẫn đạt 1.000 với model thật và Baseline vẫn 0. Đúng như kỳ vọng, vì khả năng nhớ nằm ở lớp memory (`User.md` được inject vào system prompt) chứ không nằm ở model.
- **Câu trả lời dài hơn:** model thật trả lời dài hơn template offline (*agent tokens* gần ×2). Ở Baseline, các câu trả lời dài này bị gửi lại ở mọi lượt sau, nên prompt tăng từ 21.7k lên 40.1k. Ở Advanced, recent messages đầy nhanh hơn nên số lần compact tăng từ 9 lên 28, nhờ vậy prompt chỉ tăng từ 8.6k lên 13.2k.
- **Token thật:** theo số provider báo về, Advanced dùng **ít hơn 65% input token** so với Baseline (15.8k so với 44.7k). Estimator `len/4` đánh giá thấp hơn số thật 11–19% (40.1k so với 44.7k; 13.2k so với 15.8k), có thể do tiếng Việt có dấu tốn nhiều token hơn và mỗi message có token định dạng riêng. Vì vậy cột prompt chỉ dùng để so sánh tương đối, không phải hóa đơn.
- **Hạn chế của heuristic quality:** quality của Baseline live tăng từ 1.00 lên 2.00 dù recall vẫn 0. Model trả lời trôi chảy, không dùng đúng các cụm "chưa có thông tin…" mà heuristic tìm, nên được điểm "confident" dù không trả lời được câu hỏi.

**Chi phí / rủi ro.** Mỗi agent gọi 19 lần. Ước tính chi phí theo bảng giá công bố của gpt-4o-mini lúc viết ($0.15/1M input, $0.60/1M output; cần đối chiếu lại bảng giá hiện hành): Baseline ≈ $0.0085, Advanced ≈ $0.0040 (rẻ hơn khoảng 53%), tổng lần chạy khoảng $0.013, cộng thêm 2 lượt gọi thử trước đó. Chênh lệch này sẽ lớn dần theo độ dài hội thoại, vì chi phí của Baseline tăng gần bậc hai. Rủi ro: output không xác định (temperature 0 vẫn có thể khác nhau giữa các lần), recall chấm bằng chuỗi có thể đánh rớt câu trả lời diễn đạt khác, dữ liệu hội thoại bị gửi ra dịch vụ ngoài (chỉ dùng dữ liệu giả), và nguy cơ lộ key (đã che key trong log và lỗi, `.env` nằm trong `.gitignore`).

### Tự đánh giá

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
| C10 | 10/10 | Đủ mục, có log, ghi commit code đã chạy |
| **Tổng bắt buộc** | **99/100** | |
| B1 | 3/3 | Ca thấp/cao, đối chứng ngưỡng 0 và 0.7, không giảm recall trên dataset |
| B2 | 3/3 | Đồng hồ giả xác định, tần suất kéo dài nửa chu kỳ, phân tích nguy cơ quên fact đúng |
| B3 | 4/4 | Provider từ config; log thật đã che key; so sánh offline/live 6 chỉ số + token provider; phân tích chi phí/rủi ro; core không cần key |
| **Tổng bonus** | **10/10** | Live chỉ chạy 1 lần nên chưa đo độ dao động giữa các lần |

## AI, tài liệu tham khảo và khó khăn

- **Công cụ AI**: Claude Code (Anthropic), dùng để đọc đề và lập kế hoạch (file PLAN.md, không đưa vào repo), gợi ý và viết code cho 4 module, phần bonus B1–B3, test cá nhân/bonus và bản nháp báo cáo này.
- **Cách tự kiểm chứng**: chạy từng nhóm test `cp1` → `cp4`; in hồ sơ `User.md`, summary và response cho từng câu recall của Stress; thử extractor trên từng lượt của cả hai dataset và trên các câu tự viết ngoài dataset; gài 3 lỗi cố ý để xác nhận test cá nhân bắt được, và 7 lỗi cố ý cho bonus (bỏ ngưỡng, decay không xóa, nhắc lại không tăng hits, không inject `User.md`, không che secret, Baseline live mang lịch sử thread khác): test bonus bắt được cả 7; chạy benchmark 2 lần và `diff`; chạy `check_frozen` để chắc chắn không sửa file khóa.
- **Tài liệu**: `docs/contracts.md`, `docs/student_guide.md`, `docs/RUBRIC.md`, helper `lab/src/vi_text.py`.
- **Khó khăn**: phân biệt nơi ở thật với nhiễu trong câu tiếng Việt dài có nhiều địa danh (ví dụ "Lúc đầu mình nói hiện ở Huế, nhưng thực ra … đang làm việc ở Đà Nẵng"). Tôi chọn cách xét cửa sổ vài từ quanh địa danh thay vì regex cho từng câu, và chấp nhận đánh đổi rằng cách này vẫn phụ thuộc danh sách cue/phủ định viết tay.
