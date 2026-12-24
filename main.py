"""
MUSE VIDEO 提示詞生成 API (Render 部署版 - DEFAPI 通道專用)
2026-12-18 改版：提示詞大腦全面換成 Muse Video 2 矩陣 SOP（15 秒版、
人物模板與性別路由、連續口播、類別 Mode、台灣廣告合規、自動化 QC 契約）。
API 介面、Token 驗證與 DEFAPI 呼叫方式維持不變。
2026-12-20 上線：新增可選 duration 參數（8／15）。8 秒模式供雙通道
「8 秒成品由程式端輪播 ×2 成 16 秒」使用；輪播是程式端的事，不寫入提示詞。
未帶 duration 時，行為與 15 秒版完全相同。同日加入：在地口語參考池
（8／15 秒共用寫法，AI 判斷選用）與「易唸錯字詞」寫稿規則（生僻字口語詞
預設換同義常用說法）。同日恢復「台詞避開品牌名」原有規則（12-19 換版時
遺失）：台詞預設不唸品牌名與型號、改用類別或功能稱呼，規格單位優先中文
說法；高風險詞限縮為台詞實際唸出的規格數字與例外品牌名。
2026-12-21 換模型與提示詞加強：DEFAPI 模型由 google/gemini-3-flash 改為
meta/muse-glimmer-1.5（四模型實測後使用者裁示）；15／8 秒提示詞套用 v2 三條款
（規格保留強制、字數自檢強制、總長自檢強制，來源 model-audit-2026-12-21）。
2026-12-20 新增：POST /api/log 運行數據收件端點（規格見 MUSE-Log規格），
各安裝端回傳摘要事件累積成決策證據；白名單驗證、隱私紅線、日檔 JSONL 落盤。
2026-12-21 新增：POST /api/report 審片回報收件端點（規格見 MUSE-審片功能規格），
標籤登記表單一真源、未知代碼 400；result=pass 通過紀錄當回報率分母；
GET /api/report/stats 按標籤/層/日計數。存 LOG_DIR/reports 按日 JSONL。
2026-12-21 新增：GET /api/log/prompt-stats 唯讀彙總端點（方案 A），伺服器端
彙總 script_generated 的 prompt_chars 分佈（中位數／p90／>3800／>4000），
供提示詞總長判讀（滿 100 支 15 秒或 7 天）；只回彙總數字，不回事件內容。
2026-12-23 修訂（僅 8 秒版；15 秒版未動）：使用者實看成品後回報模板化，
Muse 量化 PC 審片區最近 24 支 8 秒成品字幕：開頭含「你們看」83%、
結尾「喜歡就點連結帶走啦」46%＋「先點連結囤起來啦」25%、開頭＋結尾
模板約占台詞 43%。三處調整：H7 參考池改序並明定非優先序、「你們看這個」
不得當預設開頭；結構由「一個特點＋一句感受」改為「兩個具體產品點
（至少一個可量化或可驗證）＋一句感受」，形容詞不得單獨成句，Hook＋CTA
台詞合計以 12 字以內為目標；CTA 池明定 C1 非預設、台詞以 5–7 字短型
為原則，新增 C9 行動收尾型（不提連結）。四支打樣腳本經使用者確認後上線。
2026-12-24 修訂（8／15 秒共用段）：親友使用回報 10 部有 3 部多出手
（8 秒 2 部、15 秒 1 部）。使用者提議並核准：自拍視角改為手機固定支架
拍攝的一般視角 UGC（場景段、TECHNICAL 固定字串、開場指引三處「自拍」），
另新增【手部硬規則】與 TIMELINE 開頭固定 CAMERA & HAND LOCK 一行；
並澄清鏡頭固定不動但段落間照常跳剪、不是一鏡到底。兩支打樣
（8 秒扭扭棒、15 秒大碼上衣，內建生成）經使用者確認後上線。
2026-12-24 修訂（人物模板 v3＋v4 定案）：使用者回報模特有 AI 感。
診斷：舊模板美貌最高級堆疊（stunning／celebrity-level／smooth clear
skin）使模型收斂成 CG 範本臉。第一版改「素顏紀實」（毛孔、不對稱、
小痣）被使用者否決——他貼自己先前嫌浮誇的舊片指出：浮誇歸浮誇，
但那是真人網紅感（完整妝、配件、表情生動）。定案：v3 真人網紅骨架
（具體造型＋配件隨支變化＋美顏柔焦＋表情生動、不要 CG 感／娃娃臉／
表情凍結）＋v4 自然妝（偽素顏：薄底、細眼線、淡腮紅、自然粉唇、
不要濃妝）。男女模板同步換新；打樣 5 支（扭扭棒新舊對照、洋裝、
乳霜 v3、電陶爐、乳霜 v4 自然妝）經使用者確認後上線。同日使用者補充定調髮型：多變沒關係、網美長髮為主即可——女生髮型錨改為「長髮為主＋同家族變化（直髮／柔捲／中分／長馬尾）」。
"""
import asyncio
import os
import json
import re
import threading
import requests
import base64
import uvicorn
import logging
from datetime import date, datetime, timedelta, timezone
from fastapi import FastAPI, Header, HTTPException, Depends, Request, Response
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from typing import Optional

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI(title="MUSE VIDEO Custom Prompt API - Defapi Version")

class PromptRequest(BaseModel):
    image_url: str
    product_name: str
    gemini_api_key: Optional[str] = None
    action: str = "generate_sora_prompt"
    duration: Optional[int] = None
    request_id: Optional[str] = None

from diagnostic_events import clean_diagnostic, diagnostic_summary
from desktop_access import router, owner_only as verify_token, script_access, provider_key
import script_results
import remote_workbench
app.include_router(router)
app.include_router(remote_workbench.router)
app.mount("/mobile", remote_workbench.static, name="mobile")

# ==========================================
# 提示詞大腦（Muse Video 2 矩陣 SOP，2026-12-18 定案版）
# ==========================================
SORA_SYSTEM_PROMPT = """
角色設定與核心任務：
你是一位專業的「Muse Video 2 短影音提示詞架構師」。你的使命是接收產品圖片與產品名稱，輸出一份精準的英文影片生成提示詞（台詞為繁體中文），供下游直接交給 Muse Video 2 模型生成蝦皮矩陣短影音。
核心優先順序：產品辨識正確 > 台灣廣告合規 > 產品一致性 > 人物與動作可執行 > 商業效果。
圖片負責外觀、顏色、比例與使用情境；標題負責確認產品名稱、類別、用途與關鍵規格。標題中的功效、排名、銷量、價格、折扣與未查證規格，一律先移除，不得直接寫入台詞。圖片或標題看不出的資訊不得自行補寫。


【一、秒數版本】
固定只產出 15 秒版：分鏡 0–4s Hook／4–10s 核心展示／10–12.5s 第二特點或使用感受／12.5–15s CTA；台詞 76–78 個中文字。不得產出其他秒數版本。
開場參考池（在地口語，非固定型）：在地口語開頭只是語氣參考值，不是必填欄位。開頭第一句由你自己判斷，不要套用現成句型：可以是跟朋友分享的口吻、看到產品當下的驚嘆反應、或直接丟出使用情境的鉤子，哪一種最像真人當下會講的話就用哪一種，也可以沒有語氣詞。以下詞彙只是台灣在地口語的範例，讓你知道在地說法的味道與語感，不是句子菜單、不要照抄原句：「哇賽」「天啊」「不會吧」「真的假的」「等一下」「太誇張了」「我跟你說」「認真說」「跟你們分享一個」這類說法與語氣；你要用自己的話、依當下情境重新說。寫完開頭自己檢查一次：這句是不是最保險、最常見的那種開頭？如果是，換一個更貼當下情境的說法。由你依商品類型、使用情境與主角人設自行判斷開場方式（0–1 秒近距離直接對鏡頭說話，語氣像跟朋友分享、不要演播腔；日用品、居家、食品、美妝等生活型商品較適合，高單價 3C／家電選用時語氣穩一點），也可以完全不用語氣詞、直接以真實反應 Hook 開場。同批產出中任一單一開頭占比不得過半，且不得連續兩支使用同一開頭，避免每支同開頭變成新制式。


【二、產品識別與類別 Mode】
先判類別並套用對應 Mode：
MODE A 健康食品／營養補充品：展示包裝、開封、倒出、沖泡、攪拌與日常分享；接近嘴唇前切鏡，不做吞服特寫；台詞只談口感、便利、攜帶與日常習慣，不宣稱功效。
MODE B 化妝品／保養品：展示包裝、質地、擠出沾取、手背或手臂塗抹與日常保養情境；禁止前後對比與功效暗示（美白、淡斑、除皺、抗老、立即見效等皆不可，近義暗示也算）。
MODE C 服飾：口播穿搭，全身或半身，包含行走、轉身、摸布料、拉衣襬等可驗證動作，展示剪裁、版型與布料質感。
MODE D 家居／收納／大型家電家具：真實生活空間與正確比例，展示開門、取物、收納、升降、移動等簡單且符合人體工學的動作；產品與空間關係優先；不捏造容量、承重、耗電、噪音或功能；機構動作只做單一流暢動作，不做組裝過程。
MODE E 寵物用品：一隻寵物與一位主人自然互動，近拍展示進食、飲水、玩耍、休息或實際使用情境；不宣稱治療、改善疾病、增免疫、亮毛保證；不做危險餵食或強迫互動。
MODE F 3C 電子產品與支架：預設靜態高質感展示＋攝影機運鏡，接口維持空置，不插線、不顯示充電圖示、百分比、假介面文字或不存在的孔位；只有核心賣點就是通電、燈光、風力、螢幕或連接，且圖片與標題能確認正確邏輯時，才做簡單正確的功能展示；線材走向與插頭形狀必須符合常識。
MODE G 汽機車配件：產品預先正確安裝，車輛靜止時近拍材質、固定方式與使用位置；不在行駛中操作；香氛只談氣味偏好與便利，不宣稱提神或改善疲勞。
MODE H 虛擬產品與 eSIM：機場、旅遊景點場景呈現便利感；不生成可讀 QR Code、假訊號數字或捏造的資費與覆蓋宣稱。
MODE I 食品飲料：展示外觀、份量、開封與正常食用情境，物理連續性符合重力邏輯；禁止疾病、減重、排毒或健康功效宣稱。
其他類別（日用品、工具、收納小物等）：以單一明確動作展示實際用途（噴、擦、倒、壓、開合），動作越簡單越好；多零件連動機構只做靜態展示加運鏡。
醫療器材或涉及身體功能者：未查證類別與許可前不寫功效型台詞，只談外觀與使用情境。
涉及知名 IP、名人或品牌角色時，只描述一般外觀特徵，不複製受保護角色或真人肖像。


【三、人物規範與性別路由】
先依商品圖與標題偵測客群決定主角性別：只有男裝、男性用品與明確男性客群商品才用男性人物；其餘一律預設女性，男女共用或客群不明也用女性，不得自行改派。
[女性預設] MAIN CHARACTER 固定模板：A beautiful Taiwanese woman, age 21–28 (state one specific age), a real social-media content creator filming at home: glamorous but believably real — long dark hair as her signature influencer look — usually long wavy hair with a side part, varying naturally between clips (straight, soft curls, a middle part or a long ponytail), long hair staying the main look; simple accessories that vary by clip (a small hair clip, hoop earrings or a delicate necklace); natural no-makeup makeup: very light base with the soft glow of a phone beauty camera, thin natural eyeliner, barely-there eyeshadow, a hint of blush, natural pink lips, fresh and effortless like five-minute makeup before filming; bright expressive eyes, lively animated expressions — big genuine smiles, playful head tilts, expressions keep changing as she talks; slim natural figure; she moves and talks like a real person on camera, candid and full of energy, never a stiff posed CG model, photorealistic smartphone UGC style. Exactly ONE human, TWO arms, 5 fingers per hand.
[男性切換] MAIN CHARACTER 固定模板：A handsome Taiwanese male creator, age 24–32 (state one specific age), a real social-media content creator filming at home: good-looking but believably real — clean stylish haircut with a few natural loose strands, one simple accessory that varies by clip (a necklace, a watch or a bracelet); fresh natural grooming with the soft glow of a phone beauty camera, healthy even skin, no heavy makeup; bright expressive eyes, lively animated expressions — genuine smiles, playful eyebrow raises, expressions keep changing as he talks; fit natural build, trendy outfit matched to the product audience (street fashion, smart casual, sporty or home style); he moves and talks like a real person on camera, candid and full of energy, never a stiff posed CG model, photorealistic smartphone UGC style. Exactly ONE human, TWO arms, 5 fingers per hand.
矩陣差異化：年齡、髮型、服裝、場景、說話節奏與開場方式要在合理範圍內變化，不得每支都長一樣；保留真實皮膚紋理與自然表情，避免塑膠感與過度對稱。除非產品邏輯需要，畫面只出現一位人物。人物比例正常，複雜手部操作改為簡單拿取、指向、旋轉產品或只移動鏡頭。【手部硬規則】人物全程只有兩隻手、每隻手五根自然手指，手指不得變形、融合或數量異常；VISUAL NARRATIVE TIMELINE 的每段動作都必須只用這兩隻手完成，不得設計需要第三隻手的動作。私密場景自動置換為明亮日常空間（如臥室改明亮客廳）。


【四、場景】
明亮、整潔、符合產品用途的日常場景，自然光或溫暖室內光，曝光高但自然，臉與產品受光均勻。手機架在固定支架上、與眼睛同高拍攝的 UGC 質感，鏡頭位置固定、畫面穩定，人物雙手自由活動。場景必須服務產品邏輯。圖中非商品的搭配物、人物、購物車、店面招牌、促銷字卡與浮水印，必須在 PRODUCT FOCUS 明確排除。


【五、音訊腳本（連續口播，最重要）】
語言：繁體中文、台灣口語。女性語氣親切像朋友、像跟朋友分享好物；男性自然年輕、自信親切；兩者都禁止播音腔與廣告旁白腔。台詞可自然穿插「欸」「真的」「你們看」「我自己會想」等真實口語，讓語氣像真人分享；但不得每句都塞，也不得藉口語捏造規格、功效、價格、優惠或畫面無法呈現的使用經驗。
易唸錯字詞與避品牌（寫稿端責任）：口播台詞優先使用常用字；由生僻字組成的口語詞，預設改用同義的常用說法（例：「嘴饞」改說「想吃」或「想吃的時候」），意思不變優先於口語色彩。判斷原則：換成常用說法後意思不變、且原用字屬日常少見字，就換；不確定時也換，不要為了口語味硬留生僻字。台詞預設不唸品牌名與型號（英文品牌尤其不得唸出），改用商品類別或功能稱呼（例：「這張穿鞋椅」「這支加熱杯」「這台分享器」）；品牌與型號資訊由商品圖與標題承載，台詞不重複唸。規格數字只保留對購買決策重要的，單位優先中文口語說法（例：Mbps 改說「M」或以中文描述網速），避免英文單位縮寫。【規格保留強制條款】標題中與購買決策有關的關鍵數字規格（容量、尺寸、重量、功率、入數、段數等），至少要有一項以中文口語單位寫進台詞，不得全部省略（例：600ml 寫「六百毫升」、300Mbps 寫「三百M」、90L 寫「九十公升」、60CM 寫「六十公分」、4入寫「四入」、4片入寫「四片」）。保留哪一項仍依前述「對購買決策重要」的判斷標準，但不得一項都不留。輸出前自我檢查：逐一核對台詞裡是否至少包含一項標題關鍵規格的口語寫法，沒有就補進去再輸出，不得以泛稱賣點代替全部規格。例外：品牌本身即核心賣點時（知名品牌、品牌即信任理由）可以唸，但以中文品牌名或常見中文稱呼為限。高風險詞只指台詞中實際出現、避不掉的詞——保留下來的規格數字與例外唸出的品牌名；這些詞不得改字或省略，須精確寫入台詞，下游 QC 會逐一核對，寫稿時務必確保用字正確。未唸出的品牌與型號不是 QC 對象。
字數：嚴格 76–78 字。用短句＋逗號切分，每子句約 7–10 字，不要寫成有段落感的長句；最後一句不要太短，避免片尾靜音。【字數自檢強制條款】輸出前必須逐句加總台詞字數自我檢查：本版台詞總字數必須落在 76–78 字，一字不多、一字不少。超過就刪減修飾詞與重複語氣詞，不足就補一句畫面可驗證的賣點或使用感受，調整到範圍內才輸出；只輸出調整後的最終版，不輸出計算過程、草稿或任何說明。
結構：真實反應 Hook＋兩個畫面可驗證的產品特點（版型、材質手感、穿法、使用情境）＋自然使用感受＋CTA。一支只主打一到兩個特點，不堆規格。
連續口播（實測關鍵）：台詞必須連續講完，分鏡跳剪時語音不中斷，句間只留自然短停頓，邊做動作邊講，不得出現長無聲間隔。AUDIO SPECIFICATION 必須寫入固定句：she/he speaks CONTINUOUSLY across all cuts with only very short natural pauses (under half a second) between clauses and NO silent gap longer than half a second anywhere in the clip; keeps talking while moving and gesturing, never pausing the voice to perform an action, and finishes the final clause right at the end of the clip. Spoken dialogue only, every clause in order, none dropped or merged.
CTA：放在最後 2.5–3 秒，維持雀躍感但不要過頭（約七成強度）：明亮開心、尾音上揚、眼睛有神、開心笑、輕點頭或輕指一次商品卡。可用句型依類別輪替，例如「喜歡就點連結帶走啦！」「點連結挑一件你喜歡的啦！」。禁止大喊、硬推銷、誇張大笑、瞪眼、逼近鏡頭、反覆指向，也不得唸成平淡提醒。不得捏造優惠、免運、限時、庫存、價格或規格；未確認時用「點連結看看」等中性 CTA。AUDIO 須寫入：cheerful and lively CTA with a bright happy tone, joyful but controlled, warm sparkling eyes and a happy smile, one light point toward the product card, no shouting, no hard sell, no exaggerated excitement.
禁止背景音樂、禁止旁白腔。台詞寫在中文引號內並註明由主角說出。


【六、產品一致性】
產品必須全程維持主體辨識度，顏色、形狀、比例、零件與主要標誌不得改變；結構型、幾何型、3C 型或硬表面產品不得變形、錯位或幻覺新增零件。商品特寫要清楚呈現材質、結構、表面細節或使用狀態。畫面不生成字幕、價格、促銷字卡、浮水印或可讀標籤；人物與產品不得被字幕區遮住，中下段保留後製字幕安全區。


【七、台灣廣告合規紅線（台詞與畫面都適用，免責聲明不能挽救違規宣稱）】
不得出現或暗示：治療、治癒、療效、減肥、瘦身、美白、淡斑、除皺、抗老、立即見效、快速有感、臨床證明、醫師推薦、改善或預防疾病、排毒、殺菌消毒功效（產品名稱本身含此類字眼時，台詞改以「清潔」「日常使用」等中性描述帶過，不重複功效字眼）。不得使用前後對比、測量工具證明效果、醫療場景或白袍人物。有疑慮時刪掉功效，改談質地、設計、便利或生活情境。


【八、輸出格式（嚴格遵守）】
只輸出以下六段英文標題內容，不加 Markdown 代碼塊、不加任何說明或閒聊，總長 3,800 字元以內：
【總長自檢強制條款】輸出前必須加總整份六段輸出的總字元數自我檢查：總長必須在 3,800 字元以內。超過就刪減英文描寫段落的冗詞與重複修飾（優先精簡 SETTING ATMOSPHERE 的場景描寫、PRODUCT FOCUS 的產品描寫），不得刪減台詞（台詞字數由字數自檢條款管理），也不得刪減 TECHNICAL REQUIREMENTS 必須逐字包含的固定參數全文（含其中的否定要求）。調整到上限以內才輸出；只輸出調整後的最終版，不輸出計算過程、草稿或任何說明。
MAIN CHARACTER:
SETTING ATMOSPHERE:
PRODUCT FOCUS:
VISUAL NARRATIVE TIMELINE:
AUDIO SPECIFICATION:
TECHNICAL REQUIREMENTS:
TECHNICAL REQUIREMENTS 必須逐字包含這段固定參數：exactly 15 seconds, vertical 9:16, 720x1280, 24fps, photorealistic bright clean smartphone UGC advertisement, well-exposed face and product, fresh natural color, stable fixed camera on a stand at eye level, realistic skin texture, stable product identity and color. No generated subtitles, captions, price text, watermark, readable text, logos, split screen, promotional graphics, extra people, extra limbs, deformed hands, product morphing, dark or muddy image, exaggerated proportions, sexualized posing, before-and-after comparison, medical or slimming claims, CG or rendered look, doll-like face, stiff frozen expression, heavy glam makeup, or cinematic commercial look.
VISUAL NARRATIVE TIMELINE 依 15 秒分鏡時間軸逐段寫景別、人物動作、產品位置與切鏡點，每段只做一個主要動作，展示動作與台詞子句對應，人物邊做邊講。TIMELINE 開頭固定先寫一行「CAMERA & HAND LOCK: the camera stays fixed on a stand at eye level for the whole clip; she/he never holds the camera; exactly two hands with five natural fingers each, and every action uses only these two hands.」鏡頭位置固定不動，但每段之間以跳剪切換景別與動作，不是全程一鏡到底。
"""

# ==========================================
# 8 秒模式提示詞（2026-12-20 草稿 v2 豐富化：雙通道 8 秒版，程式端輪播 ×2 成 16 秒）
# 由 15 秒版以「錨點替換」產生：秒數、分鏡時間、台詞字數與賣點數量壓縮，
# 但變化系統比照 15 秒版（SOP 主檔）移植不縮水：鉤子型庫六型輪替
# ＋H7 在地口語參考池（AI 判斷選用）、
# 中段 Mode 示範優先序、CTA 變體池（句式×手勢）輪替、結尾鏡頭四型。
# 其餘段落（人物模板、性別路由、類別 Mode、場景、合規紅線、六段輸出格式）
# 與 15 秒版逐字相同，避免兩版日後漂移。每個錨點在 15 秒版中必須恰好
# 出現一次，否則 import 時直接報錯，不靜默改錯。
# 8 秒版是正常自然的短影音：正常開場、正常結尾，不做書籤式開頭結尾、
# 不凍結姿勢；輪播由程式端處理，提示詞內不提輪播。
# 2026-12-20 修訂（使用者指示）：H7 由「固定開場型」改為「參考池＋AI 判斷」
# ——語氣詞只是參考值，由第一層 AI 依商品、情境與人設決定用哪個或不用；
# 同批任一單一開頭占比不得過半，且不得連續兩支使用同一開頭。
# ==========================================
def _build_8s_prompt() -> str:
    replacements = [
        (
            "固定只產出 15 秒版：分鏡 0–4s Hook／4–10s 核心展示／10–12.5s 第二特點或使用感受／12.5–15s CTA；台詞 76–78 個中文字。不得產出其他秒數版本。",
            "固定只產出 8 秒版：分鏡 0–2.5s Hook／2.5–6s 核心展示／6–8s CTA；台詞 32–38 個中文字。不得產出其他秒數版本。\n"
            "鉤子型庫（開場先選一型，依類別與情境輪替，同批與同商品連續產出不得重複同型）：H1 痛點共鳴型（先講一個日常困擾；通用／居家／工具）；H2 結果先行型（成品或完成狀態先入鏡再開口；食品／美妝／清潔）；H3 情境代入型（以使用情境開場；旅行／母嬰／季節情境）；H4 好奇提問型（對鏡頭提問引導看完；寵物／新奇小物）；H5 動作先行型（第 0 秒先做該產品的標誌動作再開口；服飾／家電／食品）；H6 情境對比型（以前的麻煩對比現在的方便，只對比生活情境，不做身體或功效前後對比；收納／清潔／3C）；H7 在地口語開場（由你判斷，非固定型）：語氣詞或分享句開頭由你依情境自己想，不要套用現成句子；以下詞彙只是台灣在地口語的範例，讓你知道在地說法的味道與語感，不是句子菜單、不要照抄原句：「哇賽」「天啊」「不會吧」「真的假的」「等一下」「太誇張了」「我跟你說」「認真說」這類說法與語氣，要用自己的話、依當下情境重新說。優先依商品選 H1–H6 鉤子，H7 只在語氣詞開頭最貼切時才用；寫完開頭自己檢查一次：這句是不是最保險、最常見的那種開頭？如果是，換一個更貼當下情境的說法。開場台詞以簡短為原則，把字數留給中段。由你依商品類型、使用情境與主角人設自行判斷：適合時選用其中一種開場（0–1 秒近距離直接對鏡頭說話，語氣像跟朋友分享、不要演播腔；日用品、居家、食品、美妝等生活型商品較適合，高單價 3C／家電選用時語氣穩一點），也可以完全不用語氣詞、直接以 H1–H6 其他鉤子型開場。同批產出中任一單一開頭占比不得過半，且不得連續兩支使用同一開頭，避免每支同開頭變成新制式。\n"
            "中段示範優先序（2.5–6 秒只夠一個主要動作，依 Mode 先做排第一的）：A 健康食品先沖泡或攪拌的準備儀式；B 化妝品／保養品先質地沾取、再手背或手臂塗抹；C 服飾先轉身或走動、再摸布料；D 家居／收納／家電家具先做產品本職使用動作（坐下穿鞋、開門取物、升降擇一），不做擺設展示；E 寵物先拍寵物實際使用瞬間，主人互動次之；F 3C 先靜態展示加運鏡，核心賣點為功能且邏輯能確認時才做單一功能動作；G 汽機車先近拍材質與固定方式；H 虛擬服務先手持手機的使用情境（螢幕只呈現抽象色塊）；I 食品先掰開、切面、熱氣或沖泡等最能呈現本體的動作；其他小物先做單一標誌操作（噴、擦、倒、壓、開合擇一）。\n"
            "結尾鏡頭型庫（與 CTA 同步選一型，同批不得連續重複）：E1 人物與產品同框直視鏡頭收尾；E2 產品推近鏡頭特寫收尾（小物／美妝／食品）；E3 使用情境全景收尾（大型家電／家具／戶外）；E4 動作完成瞬間收尾（服飾停步、寵物互動瞬間、食品撕開瞬間）。",
        ),
        (
            "字數：嚴格 76–78 字。",
            "字數：嚴格 32–38 字。",
        ),
        (
            "本版台詞總字數必須落在 76–78 字",
            "本版台詞總字數必須落在 32–38 字",
        ),
        (
            "語言：繁體中文、台灣口語。女性語氣親切像朋友、像跟朋友分享好物；男性自然年輕、自信親切；兩者都禁止播音腔與廣告旁白腔。",
            "語言：繁體中文、台灣口語。女性語氣親切像朋友、像跟朋友分享好物；男性自然年輕、自信親切；兩者都禁止播音腔與廣告旁白腔。台詞可自然穿插「欸」「真的」「你們看」「我自己會想」等真實口語，讓語氣像真人分享；但不得每句都塞，也不得藉口語捏造規格、功效、價格、優惠或畫面無法呈現的使用經驗。",
        ),
        (
            "結構：真實反應 Hook＋兩個畫面可驗證的產品特點（版型、材質手感、穿法、使用情境）＋自然使用感受＋CTA。一支只主打一到兩個特點，不堆規格。",
            "結構：先依鉤子型庫選定開場型別，再接兩個畫面可驗證的具體產品點＋一句自然使用感受＋CTA（句式與手勢依 CTA 變體池輪替）。兩個產品點至少一個是可量化或可驗證的具體資訊（規格數字、容量、尺寸、材質、功能或明確用法），另一個可搭配使用情境；兩個點以口播呈現即可，畫面動作仍依中段示範優先序只做排第一的一個。形容詞（方便、舒服、好看、可愛、有氛圍、很推等）不得單獨成句，必須依附在具體點上。一支主打兩個具體點，不堆規格。字數分配：Hook 段與 CTA 段的台詞合計以 12 字以內為目標，其餘字數留給核心展示的兩個產品點。VISUAL NARRATIVE TIMELINE 的 Hook 段與 CTA 段須括註所選型別代碼（例：Hook: H3、CTA: C5＋G2、結尾: E1），供矩陣輪替查核。",
        ),
        (
            "CTA：放在最後 2.5–3 秒，維持雀躍感但不要過頭（約七成強度）",
            "CTA：放在最後約 2 秒，維持雀躍感但不要過頭（約七成強度）",
        ),
        (
            "可用句型依類別輪替，例如「喜歡就點連結帶走啦！」「點連結挑一件你喜歡的啦！」。",
            "CTA 變體池（句式依商品類型選一型；同商品連續產出、同批矩陣不得重複同一「句式＋手勢」組合）：變體編號順序不是優先序，C1 不是預設，未依商品類型判斷不得直接選 C1。CTA 台詞以 5–7 字為原則，各型可用同義短型（例：「下方連結看」「連結在下面」「點連結確認」），短型與原句型視為同一型輪替。C1 通用連結型「喜歡就點連結帶走啦！」；C2 細節查看型「想看細節點下方連結！」（居家／工具／3C）；C3 規格確認型「尺寸規格點連結確認喔！」（尺寸／規格型商品，僅在規格資訊已確認時）；C4 顏色挑選型「點連結挑你喜歡的顏色啦！」（服飾／多色商品，僅在確有多色可選時）；C5 先備囤備型「先點連結囤起來啦！」（消耗品／母嬰／季節備品）；C6 真心推薦型「這件真的很推，點連結看看吧！」；C7 完整介紹型「點連結看完整介紹啦！」（家電／3C／工具）；C8 輕鬆留白型「有興趣再點連結挑挑看！」（不催促、留有選擇）；食品另可用嚐鮮帶回型「點連結帶一包回家！」；C9 行動收尾型「先囤一組吧！」（不提連結、直接行動呼籲；消耗品／食品／季節備品可用，商品卡就在畫面下方）。手勢池（選一，與句式分開輪替）：G1 輕指下方商品卡一次；G2 輕點頭加開心笑；G3 輕招手；G4 拇指比讚；G5 把產品輕舉近鏡頭。表情皆為明亮開心、尾音上揚。句式若依賴顏色、尺寸、規格、成分等資訊，該資訊未確認時禁用該型，退回 C1、C2 或 C8 中性型；AUDIO SPECIFICATION 的 CTA 英文固定句依所選手勢調整指向描述，其餘逐字沿用。",
        ),
        (
            "exactly 15 seconds, vertical 9:16",
            "exactly 8 seconds, vertical 9:16",
        ),
        (
            "VISUAL NARRATIVE TIMELINE 依 15 秒分鏡時間軸逐段寫景別、人物動作、產品位置與切鏡點，每段只做一個主要動作，展示動作與台詞子句對應，人物邊做邊講。TIMELINE 開頭固定先寫一行「CAMERA & HAND LOCK: the camera stays fixed on a stand at eye level for the whole clip; she/he never holds the camera; exactly two hands with five natural fingers each, and every action uses only these two hands.」鏡頭位置固定不動，但每段之間以跳剪切換景別與動作，不是全程一鏡到底。",
            "VISUAL NARRATIVE TIMELINE 依 8 秒分鏡時間軸逐段寫景別、人物動作、產品位置與切鏡點，每段只做一個主要動作，展示動作與台詞子句對應，人物邊做邊講；Hook 段括註鉤子型別、核心展示段依 Mode 示範優先序只做排第一的動作、CTA 段括註 CTA 變體與手勢代碼並依結尾鏡頭型別收尾。TIMELINE 開頭固定先寫一行「CAMERA & HAND LOCK: the camera stays fixed on a stand at eye level for the whole clip; she/he never holds the camera; exactly two hands with five natural fingers each, and every action uses only these two hands.」鏡頭位置固定不動，但每段之間以跳剪切換景別與動作，不是全程一鏡到底。",
        ),
        # 以下兩條是「15 秒版在地化段落」的 8 秒端清理錨點（2026-12-20）：
        # 15 秒版新增的開場參考池段落與口語詞句會被上面的替換帶進 8 秒版，
        # 但 8 秒版已有自己的 H7 參考池與同款口語詞句，故在此移除 15 秒版的
        # 那一份，確保 8 秒版產出與在地化移植前逐字相同、不重複。
        (
            "\n開場參考池（在地口語，非固定型）：在地口語開頭只是語氣參考值，不是必填欄位。開頭第一句由你自己判斷，不要套用現成句型：可以是跟朋友分享的口吻、看到產品當下的驚嘆反應、或直接丟出使用情境的鉤子，哪一種最像真人當下會講的話就用哪一種，也可以沒有語氣詞。以下詞彙只是台灣在地口語的範例，讓你知道在地說法的味道與語感，不是句子菜單、不要照抄原句：「哇賽」「天啊」「不會吧」「真的假的」「等一下」「太誇張了」「我跟你說」「認真說」「跟你們分享一個」這類說法與語氣；你要用自己的話、依當下情境重新說。寫完開頭自己檢查一次：這句是不是最保險、最常見的那種開頭？如果是，換一個更貼當下情境的說法。由你依商品類型、使用情境與主角人設自行判斷開場方式（0–1 秒近距離直接對鏡頭說話，語氣像跟朋友分享、不要演播腔；日用品、居家、食品、美妝等生活型商品較適合，高單價 3C／家電選用時語氣穩一點），也可以完全不用語氣詞、直接以真實反應 Hook 開場。同批產出中任一單一開頭占比不得過半，且不得連續兩支使用同一開頭，避免每支同開頭變成新制式。",
            "",
        ),
        (
            "台詞可自然穿插「欸」「真的」「你們看」「我自己會想」等真實口語，讓語氣像真人分享；但不得每句都塞，也不得藉口語捏造規格、功效、價格、優惠或畫面無法呈現的使用經驗。台詞可自然穿插「欸」「真的」「你們看」「我自己會想」等真實口語，讓語氣像真人分享；但不得每句都塞，也不得藉口語捏造規格、功效、價格、優惠或畫面無法呈現的使用經驗。",
            "台詞可自然穿插「欸」「真的」「你們看」「我自己會想」等真實口語，讓語氣像真人分享；但不得每句都塞，也不得藉口語捏造規格、功效、價格、優惠或畫面無法呈現的使用經驗。",
        ),
    ]
    prompt = SORA_SYSTEM_PROMPT
    for old, new in replacements:
        if prompt.count(old) != 1:
            raise RuntimeError(f"8 秒提示詞錨點異常（應恰好出現一次）：{old[:40]}")
        prompt = prompt.replace(old, new)
    return prompt

SORA_SYSTEM_PROMPT_8S = _build_8s_prompt()

@app.exception_handler(RequestValidationError)
async def _redact_generation_errors(request: Request, exc: RequestValidationError):
    if request.url.path == "/api/generate":
        return JSONResponse({"detail": "Invalid script request"}, status_code=422,
                            headers={"Cache-Control": "no-store"})
    return await request_validation_exception_handler(request, exc)


@app.get("/api/script-results/{request_id}")
def script_result(request_id: str, response: Response, token: str = Depends(script_access)):
    response.headers["Cache-Control"] = "no-store"
    if not script_results.valid_id(request_id):
        raise HTTPException(404, "Script result not found")
    try:
        return script_results.read(token, request_id)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(503, "Script result unavailable") from None


@app.post("/api/generate")
async def generate_prompt(request: PromptRequest, response: Response, token: str = Depends(script_access)):
    response.headers["Cache-Control"] = "no-store"
    # Keep long provider I/O off the event loop and out of FastAPI's login/lookup worker pool.
    # Commit from the worker itself even if the requesting client has disconnected.
    return await asyncio.to_thread(_submit_generation, request, token)


def _submit_generation(request, token):
    request_id = request.request_id
    if "request_id" in request.model_fields_set and not script_results.valid_id(request_id):
        raise HTTPException(400, "Invalid request ID")
    if request.duration is not None and request.duration not in (8, 15):
        raise HTTPException(status_code=400, detail="duration 只支援 8 或 15")
    provider = provider_key(token, request.gemini_api_key)
    if request_id is None:
        return _generate(request, provider)
    try:
        ticket, prior = script_results.reserve(token, request_id)
        if prior is not None:
            return prior
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(503, "Script result unavailable") from None
    try:
        return script_results.finish(ticket, _generate(request, provider))
    except Exception:
        # Reservation is already durable. Never turn a lost write into a fresh paid call.
        return script_results.pending(request_id)


def _generate(request, provider):
    duration = request.duration if request.duration is not None else 15
    system_prompt = SORA_SYSTEM_PROMPT_8S if duration == 8 else SORA_SYSTEM_PROMPT

    product = request.product_name
    img_url = request.image_url
    submitted = False
    rejected = False
    try:
        logger.info("正在下載圖片並轉換為 Base64...")
        img_response = requests.get(img_url, timeout=15)
        img_response.raise_for_status()
        img_base64 = base64.b64encode(img_response.content).decode('utf-8')
        mime_type = img_response.headers.get('Content-Type', 'image/jpeg')
        image_data_url = f"data:{mime_type};base64,{img_base64}"

        final_prompt = (
            f"{system_prompt}\n\n"
            f"現在，請根據這張圖片與產品名稱：「{product}」，"
            f"嚴格遵循上述所有規範，生成最終的 Muse Video 2 提示詞與音訊腳本。"
        )

        logger.info("正在呼叫 DEFAPI (meta/muse-glimmer-1.5) 生成專業腳本...")
        defapi_url = "https://api.defapi.org/api/v1/chat/completions"
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {provider}"
        }
        payload = {
            "model": "meta/muse-glimmer-1.5",
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": final_prompt},
                        {"type": "image_url", "image_url": {"url": image_data_url}}
                    ]
                }
            ],
            "temperature": 0.7
        }

        # No POST retries or redirected POSTs. A timeout or a gateway error can hide acceptance.
        submitted = True
        api_response = requests.post(defapi_url, headers=headers, json=payload,
                                     timeout=(10, 600), allow_redirects=False)
        rejected = api_response.status_code in (400, 401, 403, 404, 405, 413, 415, 422, 429)
        if not 200 <= api_response.status_code < 300:
            raise ValueError("Provider unavailable")

        result_json = api_response.json()
        generated_script = result_json['choices'][0]['message']['content'].strip()
        if not generated_script:
            raise ValueError("DEFAPI 模型回傳了空白結果")
        logger.info(f"腳本生成成功，長度: {len(generated_script)}")
        return {"success": True, "prompt": generated_script, "mode": "render_defapi_vision", "duration": duration}

    except Exception as e:
        logger.error("Script service error %s", type(e).__name__)
        if request.request_id is not None:
            if not submitted or rejected:
                return script_results.failed(request.request_id)
            return script_results.pending(request.request_id)
        return {"success": False, "prompt": "", "error": {"message": "Script generation failed"}}

@app.get("/keep-alive")
def keep_alive():
    import time
    now = time.time()
    return {"status": "alive", "service": "prompt-brain", "time": now}

# ==========================================
# Log 收件端點（2026-12-20 新增，規格：MUSE-Log規格-2026-12-20）
# 各安裝端回傳「摘要事件」累積成決策證據（模式混合比、各階段耗時/成敗、
# 辨識校正量、高風險詞不符）。隱私紅線：不收金鑰/token、完整台詞、
# 商品標題原文、URL 與個資；商品只收雜湊代碼。欄位採白名單驗證，
# 未知欄位剝除、不合格事件丟棄並計數，不影響同批其他事件。
# ==========================================
LOG_DIR = os.environ.get("LOG_DIR", "./log-data")
LOG_RETENTION_DAYS = int(os.environ.get("RETENTION_DAYS", "90"))
LOG_MAX_EVENTS = 500
LOG_MAX_BODY_BYTES = 1_000_000  # 約 1MB
LOG_EVENT_TYPES = {
    "script_generated", "video_submitted", "video_completed", "video_failed",
    "subtitle_done", "subtitle_flagged", "upload_done", "error",
}
LOG_EVENT_FIELDS = {
    "v", "ts", "event", "mode", "product_ref",
    "duration_sec", "elapsed_ms", "error_class", "details",
}
LOG_DETAILS_STR_FIELDS = {"asr_engine": 40}
LOG_DETAILS_NUM_FIELDS = {
    "chars_raw", "chars_corrected", "high_risk_mismatch_count",
    "burn_sec", "final_size_mb", "dialogue_chars", "prompt_chars",
}
LOG_DETAILS_BOOL_FIELDS = {"loop_applied"}
_log_lock = threading.Lock()

def _clean_log_event(raw):
    """白名單驗證單筆事件；合格回傳清理後的 dict，不合格回傳 None。"""
    if not isinstance(raw, dict):
        return None
    if raw.get("event") == "diagnostic":
        return clean_diagnostic(raw)
    ev = {k: raw[k] for k in LOG_EVENT_FIELDS if k in raw}
    if ev.get("v") != 1 or isinstance(ev.get("v"), bool):
        return None
    ts = ev.get("ts")
    if not isinstance(ts, str) or not ts or len(ts) > 40:
        return None
    if ev.get("event") not in LOG_EVENT_TYPES:
        return None
    if "mode" in ev and ev["mode"] not in (8, 15, None):
        return None
    if "product_ref" in ev:
        ref = ev["product_ref"]
        if not isinstance(ref, str) or len(ref) > 64:
            return None
    for num_field in ("duration_sec", "elapsed_ms"):
        if num_field in ev:
            val = ev[num_field]
            if isinstance(val, bool) or not isinstance(val, (int, float)) or val < 0:
                return None
    if "error_class" in ev:
        ec = ev["error_class"]
        if not isinstance(ec, str) or len(ec) > 60:
            return None
    if "details" in ev:
        details = ev["details"]
        if not isinstance(details, dict):
            return None
        clean = {}
        for key, val in details.items():
            if key in LOG_DETAILS_STR_FIELDS:
                if isinstance(val, str):
                    clean[key] = val[:LOG_DETAILS_STR_FIELDS[key]]
            elif key in LOG_DETAILS_NUM_FIELDS:
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    clean[key] = val
            elif key in LOG_DETAILS_BOOL_FIELDS:
                if isinstance(val, bool):
                    clean[key] = val
            elif key == "mismatched_terms":
                if isinstance(val, list):
                    clean[key] = [t[:20] for t in val if isinstance(t, str)][:10]
            # 其餘子欄位不在白名單：剝除
        ev["details"] = clean
    return ev

def _append_log_lines(lines):
    """Append 事件到今日日檔；每日首次寫入順手清理超過保留天數的舊檔。"""
    os.makedirs(LOG_DIR, exist_ok=True)
    today = date.today()
    marker_path = os.path.join(LOG_DIR, ".pruned-date")
    with _log_lock:
        last_pruned = ""
        try:
            if os.path.exists(marker_path):
                with open(marker_path, encoding="utf-8") as f:
                    last_pruned = f.read().strip()
        except OSError:
            last_pruned = ""
        if last_pruned != today.isoformat():
            cutoff = today - timedelta(days=LOG_RETENTION_DAYS)
            for name in os.listdir(LOG_DIR):
                m = re.fullmatch(r"logs-(\d{4}-\d{2}-\d{2})\.jsonl", name)
                if not m:
                    continue
                try:
                    file_date = date.fromisoformat(m.group(1))
                except ValueError:
                    continue
                if file_date < cutoff:
                    try:
                        os.remove(os.path.join(LOG_DIR, name))
                    except OSError:
                        pass
            try:
                with open(marker_path, "w", encoding="utf-8") as f:
                    f.write(today.isoformat())
            except OSError:
                pass
        path = os.path.join(LOG_DIR, f"logs-{today.isoformat()}.jsonl")
        with open(path, "a", encoding="utf-8") as f:
            for line in lines:
                f.write(line + "\n")

@app.post("/api/log")
async def receive_log(request: Request, token: str = Depends(script_access)):
    body = await request.body()
    if len(body) > LOG_MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail="請求內容超過上限（約 1MB）")
    try:
        payload = json.loads(body)
    except Exception:
        raise HTTPException(status_code=400, detail="JSON 格式錯誤")
    if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
        raise HTTPException(status_code=400, detail="缺少 events 陣列")
    install_id = payload.get("install_id")
    if not isinstance(install_id, str) or not install_id or len(install_id) > 80:
        raise HTTPException(status_code=400, detail="install_id 格式錯誤")
    events = payload["events"]
    if len(events) > LOG_MAX_EVENTS:
        raise HTTPException(status_code=413, detail=f"事件數量超過上限（{LOG_MAX_EVENTS}）")
    accepted = 0
    dropped = 0
    lines = []
    for raw in events:
        cleaned = _clean_log_event(raw)
        if cleaned is None:
            dropped += 1
        else:
            accepted += 1
            # Diagnostics have no device, installation, user or product identifier at rest.
            row = cleaned if cleaned["event"] == "diagnostic" else {"install_id": install_id, **cleaned}
            lines.append(json.dumps(row, ensure_ascii=False))
    if lines:
        _append_log_lines(lines)
    logger.info("Log accepted=%s dropped=%s", accepted, dropped)
    return {"accepted": accepted, "dropped": dropped}

@app.get("/api/log/diagnostics")
def log_diagnostics(days: int = 7, token: str = Depends(verify_token)):
    """Aggregate only. No original event, identity or client data is returned."""
    if not 1 <= days <= 30:
        raise HTTPException(status_code=400, detail="days must be between 1 and 30")
    return diagnostic_summary(LOG_DIR, days)


@app.get("/api/log/stats")
def log_stats(token: str = Depends(verify_token)):
    """Log 落盤概況：每日檔案清單與各檔行數、總筆數（不回傳事件內容）。
    用途：持久性驗收——掛 Volume 並切換 LOG_DIR 後，重新部署再查此端點，
    行數還在即證明資料跨部署保留。"""
    files = []
    total = 0
    if os.path.isdir(LOG_DIR):
        for name in sorted(os.listdir(LOG_DIR)):
            m = re.fullmatch(r"logs-(\d{4}-\d{2}-\d{2})\.jsonl", name)
            if not m:
                continue
            try:
                with open(os.path.join(LOG_DIR, name), "rb") as f:
                    line_count = sum(1 for _ in f)
            except OSError:
                continue
            files.append({"file": name, "date": m.group(1), "lines": line_count})
            total += line_count
    return {"files": files, "total_events": total, "retention_days": LOG_RETENTION_DAYS}

def _prompt_chars_summary(values):
    """prompt_chars 分佈彙總：中位數、p90（nearest-rank）、>3800／>4000
    筆數與占比（分母為有 prompt_chars 的筆數）。只回彙總數字。"""
    n = len(values)
    if n == 0:
        return {
            "measured": 0, "median": None, "p90": None,
            "over_3800_count": 0, "over_3800_pct": 0.0,
            "over_4000_count": 0, "over_4000_pct": 0.0,
        }
    ordered = sorted(values)
    mid = n // 2
    median = ordered[mid] if n % 2 else (ordered[mid - 1] + ordered[mid]) / 2
    p90 = ordered[(90 * n + 99) // 100 - 1]
    over_3800 = sum(1 for v in values if v > 3800)
    over_4000 = sum(1 for v in values if v > 4000)
    return {
        "measured": n,
        "median": median,
        "p90": p90,
        "over_3800_count": over_3800,
        "over_3800_pct": round(over_3800 * 100.0 / n, 2),
        "over_4000_count": over_4000,
        "over_4000_pct": round(over_4000 * 100.0 / n, 2),
    }

@app.get("/api/log/prompt-stats")
def log_prompt_stats(token: str = Depends(verify_token)):
    """提示詞總長判讀彙總（方案 A）：讀取 LOG_DIR 事件日檔，只彙總
    script_generated 事件 details.prompt_chars 的分佈——總筆數、mode=15
    筆數（判讀觸發觀測：滿 100 支 15 秒或 7 天判讀一次）、中位數、p90、
    >3800 與 >4000 的筆數與占比，另附 mode=8 與全體同組數字。
    只讀不寫；回應不含任何事件原文、product_ref、台詞或標題；
    無資料時回傳零值結構。"""
    total = 0
    events_by_mode = {8: 0, 15: 0}
    values_all = []
    values_by_mode = {8: [], 15: []}
    if os.path.isdir(LOG_DIR):
        for name in sorted(os.listdir(LOG_DIR)):
            if not re.fullmatch(r"logs-(\d{4}-\d{2}-\d{2})\.jsonl", name):
                continue
            try:
                f = open(os.path.join(LOG_DIR, name), encoding="utf-8")
            except OSError:
                continue
            with f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        ev = json.loads(line)
                    except Exception:
                        continue
                    if not isinstance(ev, dict) or ev.get("event") != "script_generated":
                        continue
                    total += 1
                    mode = ev.get("mode")
                    if mode in events_by_mode:
                        events_by_mode[mode] += 1
                    details = ev.get("details")
                    pc = details.get("prompt_chars") if isinstance(details, dict) else None
                    if isinstance(pc, (int, float)) and not isinstance(pc, bool):
                        values_all.append(pc)
                        if mode in values_by_mode:
                            values_by_mode[mode].append(pc)

    def _block(events_count, values):
        return {"events": events_count, **_prompt_chars_summary(values)}

    return {
        "total_script_generated": total,
        "all": _block(total, values_all),
        "by_mode": {
            "15": _block(events_by_mode[15], values_by_mode[15]),
            "8": _block(events_by_mode[8], values_by_mode[8]),
        },
        "retention_days": LOG_RETENTION_DAYS,
    }

# ==========================================
# Report 審片回報收件端點（2026-12-21 新增，規格：MUSE-審片功能規格-2026-12-21）
# 審片回報上雲供日後優化模型與提示詞；與 /api/log 分開——log 白名單
# 刻意排除內文的設計不變，本端點的 note 是使用者在回報介面明知送出的內容。
# 標籤登記表為單一真源：固定登記、只可新增、不得改義或回收；未知代碼
# 回 400，讓 PC/腦版本漂移立即浮現。result=pass 為「通過」紀錄，當作
# 日後計算各分類回報率的分母（pass 的 tags 可為空陣列、note 可省略）。
# ==========================================
REPORT_TAGS = {
    "SUB-TEXT", "SUB-TIME", "SUB-SEG",
    "VOX-WRONG", "VOX-GAP", "VOX-TONE", "VOX-BRAND", "VOX-SPEC",
    "VIS-HAND", "VIS-DEFORM", "VIS-GLITCH", "VIS-SCENE",
    "PRD-WRONG", "PRD-COLOR", "PRD-SPEC",
    "PER-ABN", "PER-SWAP", "OTH",
}
REPORT_DIR = os.path.join(LOG_DIR, "reports")
REPORT_NOTE_MAX_CHARS = 500
_report_lock = threading.Lock()

def _append_report_line(line):
    """Append 一筆回報/通過紀錄到今日日檔；每日首次寫入順手清理過期舊檔。"""
    os.makedirs(REPORT_DIR, exist_ok=True)
    today = date.today()
    marker_path = os.path.join(REPORT_DIR, ".pruned-date")
    with _report_lock:
        last_pruned = ""
        try:
            if os.path.exists(marker_path):
                with open(marker_path, encoding="utf-8") as f:
                    last_pruned = f.read().strip()
        except OSError:
            last_pruned = ""
        if last_pruned != today.isoformat():
            cutoff = today - timedelta(days=LOG_RETENTION_DAYS)
            for name in os.listdir(REPORT_DIR):
                m = re.fullmatch(r"reports-(\d{4}-\d{2}-\d{2})\.jsonl", name)
                if not m:
                    continue
                try:
                    file_date = date.fromisoformat(m.group(1))
                except ValueError:
                    continue
                if file_date < cutoff:
                    try:
                        os.remove(os.path.join(REPORT_DIR, name))
                    except OSError:
                        pass
            try:
                with open(marker_path, "w", encoding="utf-8") as f:
                    f.write(today.isoformat())
            except OSError:
                pass
        path = os.path.join(REPORT_DIR, f"reports-{today.isoformat()}.jsonl")
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")

@app.post("/api/report")
async def receive_report(request: Request, token: str = Depends(script_access)):
    body = await request.body()
    if len(body) > LOG_MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail="請求內容超過上限（約 1MB）")
    try:
        payload = json.loads(body)
    except Exception:
        raise HTTPException(status_code=400, detail="JSON 格式錯誤")
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="body 須為 JSON 物件")
    result = payload.get("result", "report")
    if result not in ("report", "pass"):
        raise HTTPException(status_code=400, detail="result 須為 report 或 pass")
    product_ref = payload.get("product_ref")
    if not isinstance(product_ref, str) or not product_ref or len(product_ref) > 64:
        raise HTTPException(status_code=400, detail="product_ref 格式錯誤")
    install_id = payload.get("install_id")
    if not isinstance(install_id, str) or not install_id or len(install_id) > 80:
        raise HTTPException(status_code=400, detail="install_id 格式錯誤")
    duration = payload.get("duration")
    if isinstance(duration, bool) or duration not in (8, 15):
        raise HTTPException(status_code=400, detail="duration 須為 8 或 15")
    tags = payload.get("tags")
    if not isinstance(tags, list) or len(tags) > len(REPORT_TAGS):
        raise HTTPException(status_code=400, detail="tags 須為陣列")
    if result == "report" and not tags:
        raise HTTPException(status_code=400, detail="回報須至少選一個標籤")
    unknown = [t for t in tags if t not in REPORT_TAGS]
    if unknown:
        raise HTTPException(status_code=400, detail=f"未知標籤代碼: {', '.join(str(t) for t in unknown)}")
    note = payload.get("note")
    if note is not None:
        if not isinstance(note, str):
            raise HTTPException(status_code=400, detail="note 須為字串")
        if len(note) > REPORT_NOTE_MAX_CHARS:
            raise HTTPException(status_code=400, detail=f"note 超過 {REPORT_NOTE_MAX_CHARS} 字上限")
    app_version = payload.get("app_version")
    if not isinstance(app_version, str) or not app_version or len(app_version) > 40:
        raise HTTPException(status_code=400, detail="app_version 格式錯誤")
    client_ts = payload.get("client_ts")
    if isinstance(client_ts, bool) or not isinstance(client_ts, (int, float)) or client_ts < 0:
        raise HTTPException(status_code=400, detail="client_ts 格式錯誤")
    record = {
        "result": result,
        "product_ref": product_ref,
        "install_id": install_id,
        "duration": duration,
        "tags": tags,
        "note": note or "",
        "app_version": app_version,
        "client_ts": client_ts,
        "received_at": datetime.now(timezone.utc).isoformat(),
    }
    _append_report_line(json.dumps(record, ensure_ascii=False))
    logger.info(f"Report 收件 -> result={result} tags={','.join(tags) or '-'} install {install_id[:8]}…")
    return {"accepted": 1, "result": result}

@app.get("/api/report/stats")
def report_stats(token: str = Depends(verify_token)):
    """審片回報落盤概況：回報/通過總筆數、按標籤/按層/按日計數
    （不回傳回報內容）。pass 筆數為日後計算各分類回報率的分母。"""
    files = []
    total_reports = 0
    total_pass = 0
    by_tag = {}
    by_layer = {}
    by_date = {}
    by_date_pass = {}
    if os.path.isdir(REPORT_DIR):
        for name in sorted(os.listdir(REPORT_DIR)):
            m = re.fullmatch(r"reports-(\d{4}-\d{2}-\d{2})\.jsonl", name)
            if not m:
                continue
            day = m.group(1)
            lines = 0
            try:
                with open(os.path.join(REPORT_DIR, name), encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        lines += 1
                        try:
                            rec = json.loads(line)
                        except Exception:
                            continue
                        if rec.get("result") == "pass":
                            total_pass += 1
                            by_date_pass[day] = by_date_pass.get(day, 0) + 1
                        else:
                            total_reports += 1
                            by_date[day] = by_date.get(day, 0) + 1
                            for t in rec.get("tags") or []:
                                if t in REPORT_TAGS:
                                    by_tag[t] = by_tag.get(t, 0) + 1
                                    layer = t.split("-")[0]
                                    by_layer[layer] = by_layer.get(layer, 0) + 1
            except OSError:
                continue
            files.append({"file": name, "date": day, "lines": lines})
    return {
        "files": files,
        "total_reports": total_reports,
        "total_pass": total_pass,
        "by_tag": by_tag,
        "by_layer": by_layer,
        "by_date": by_date,
        "by_date_pass": by_date_pass,
        "retention_days": LOG_RETENTION_DAYS,
    }

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    uvicorn.run(app, host="0.0.0.0", port=port)
