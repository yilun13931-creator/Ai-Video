"""
MUSE VIDEO 提示詞生成 API (Render 部署版 - DEFAPI 通道專用)
2026-12-18 改版：提示詞大腦全面換成 Muse Video 2 矩陣 SOP（15 秒版、
人物模板與性別路由、連續口播、類別 Mode、台灣廣告合規、自動化 QC 契約）。
API 介面、Token 驗證與 DEFAPI 呼叫方式維持不變。
"""
import os
import requests
import base64
import uvicorn
import logging
from fastapi import FastAPI, Header, HTTPException, Depends
from pydantic import BaseModel
from typing import Optional

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI(title="MUSE VIDEO Custom Prompt API - Defapi Version")

class PromptRequest(BaseModel):
    image_url: str
    product_name: str
    gemini_api_key: str
    action: str = "generate_sora_prompt"

API_TOKEN = "my_super_secret_token_123"

def verify_token(authorization: Optional[str] = Header(None)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="缺少授權 Token 或格式錯誤")
    token = authorization.split(" ")[1]
    if token!= API_TOKEN:
        raise HTTPException(status_code=403, detail="Token 驗證失敗，無權限存取")
    return token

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
[女性預設] MAIN CHARACTER 固定模板：A stunning Taiwanese woman, age 21–28 (state one specific age), celebrity-level beauty with delicate facial features, smooth clear skin with realistic natural texture, soft long flowing hair, refined light makeup with a subtle glow, bright captivating eyes, confident and graceful smile, slim elegant body proportions, content creator / influencer presence rather than a runway or commercial model, photorealistic smartphone UGC style. Exactly ONE human, TWO arms, 5 fingers per hand.
[男性切換] MAIN CHARACTER 固定模板：A handsome Taiwanese male UGC creator, age 24–32 (state one specific age), clean and stylish haircut, clear healthy-looking skin with realistic texture, fit natural build, confident relaxed expression with a friendly smile, trendy outfit matched to the product audience (street fashion, smart casual, sporty or home style), ordinary creator presence rather than a celebrity or male model. Exactly ONE human, TWO arms, 5 fingers per hand.
矩陣差異化：年齡、髮型、服裝、場景、說話節奏與開場方式要在合理範圍內變化，不得每支都長一樣；保留真實皮膚紋理與自然表情，避免塑膠感與過度對稱。除非產品邏輯需要，畫面只出現一位人物。人物比例正常，複雜手部操作改為簡單拿取、指向、旋轉產品或只移動鏡頭。私密場景自動置換為明亮日常空間（如臥室改明亮客廳）。


【四、場景】
明亮、整潔、符合產品用途的日常場景，自然光或溫暖室內光，曝光高但自然，臉與產品受光均勻。手機前鏡頭自拍 UGC 質感，輕微自然手持晃動。場景必須服務產品邏輯。圖中非商品的搭配物、人物、購物車、店面招牌、促銷字卡與浮水印，必須在 PRODUCT FOCUS 明確排除。


【五、音訊腳本（連續口播，最重要）】
語言：繁體中文、台灣口語。女性語氣親切像朋友、像跟朋友分享好物；男性自然年輕、自信親切；兩者都禁止播音腔與廣告旁白腔。
字數：嚴格 76–78 字。用短句＋逗號切分，每子句約 7–10 字，不要寫成有段落感的長句；最後一句不要太短，避免片尾靜音。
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
MAIN CHARACTER:
SETTING ATMOSPHERE:
PRODUCT FOCUS:
VISUAL NARRATIVE TIMELINE:
AUDIO SPECIFICATION:
TECHNICAL REQUIREMENTS:
TECHNICAL REQUIREMENTS 必須逐字包含這段固定參數：exactly 15 seconds, vertical 9:16, 720x1280, 24fps, photorealistic bright clean smartphone UGC advertisement, well-exposed face and product, fresh natural color, mild handheld shake, realistic skin texture, stable product identity and color. No generated subtitles, captions, price text, watermark, readable text, logos, split screen, promotional graphics, extra people, extra limbs, deformed hands, product morphing, dark or muddy image, exaggerated proportions, sexualized posing, before-and-after comparison, medical or slimming claims, or cinematic commercial look.
VISUAL NARRATIVE TIMELINE 依 15 秒分鏡時間軸逐段寫景別、人物動作、產品位置與切鏡點，每段只做一個主要動作，展示動作與台詞子句對應，人物邊做邊講。
"""

@app.post("/api/generate")
async def generate_prompt(request: PromptRequest, token: str = Depends(verify_token)):
    if not request.gemini_api_key:
        raise HTTPException(status_code=400, detail="未提供 DEFAPI 金鑰")

    product = request.product_name
    img_url = request.image_url
    logger.info(f"收到請求 -> 準備處理商品: {product}")

    try:
        logger.info("正在下載圖片並轉換為 Base64...")
        img_response = requests.get(img_url, timeout=15)
        img_response.raise_for_status()
        img_base64 = base64.b64encode(img_response.content).decode('utf-8')
        mime_type = img_response.headers.get('Content-Type', 'image/jpeg')
        image_data_url = f"data:{mime_type};base64,{img_base64}"

        final_prompt = (
            f"{SORA_SYSTEM_PROMPT}\n\n"
            f"現在，請根據這張圖片與產品名稱：「{product}」，"
            f"嚴格遵循上述所有規範，生成最終的 Muse Video 2 提示詞與音訊腳本。"
        )

        logger.info("正在呼叫 DEFAPI (google/gemini-3-flash) 生成專業腳本...")
        defapi_url = "https://api.defapi.org/api/v1/chat/completions"
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {request.gemini_api_key}"
        }
        payload = {
            "model": "google/gemini-3-flash",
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

        max_retries = 3
        api_response = None
        import time
        for attempt in range(max_retries):
            try:
                api_response = requests.post(defapi_url, headers=headers, json=payload, timeout=60)
                api_response.raise_for_status()
                break
            except requests.exceptions.HTTPError as e:
                if e.response.status_code >= 500 and attempt < max_retries - 1:
                    logger.warning(f"DEFAPI 伺服器不穩 (狀態碼: {e.response.status_code})，2 秒後進行第 {attempt + 2} 次重試...")
                    time.sleep(2)
                    continue
                else:
                    raise

        result_json = api_response.json()
        generated_script = result_json['choices'][0]['message']['content'].strip()
        if not generated_script:
            raise ValueError("DEFAPI 模型回傳了空白結果")
        logger.info(f"腳本生成成功，長度: {len(generated_script)}")
        return {"success": True, "prompt": generated_script, "mode": "render_defapi_vision"}

    except Exception as e:
        logger.error(f"生成過程發生錯誤: {str(e)}")
        return {"success": False, "prompt": "", "error": {"message": str(e)}}

@app.get("/keep-alive")
def keep_alive():
    import time
    now = time.time()
    return {"status": "alive", "service": "prompt-brain", "time": now}

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    uvicorn.run(app, host="0.0.0.0", port=port)
