"""網站文案（前台看得到的每一段字）的預設值。

首次執行 `manage.py bootstrap` 時會寫入資料庫（後台的「網站文案」），
之後一律以後台的內容為準；這裡同時是缺鍵時的執行期後備——
程式碼加了新文案而資料庫還沒補上時，前台先用這裡的值撐著，不會顯示成空白。

key 是程式碼與資料庫之間的 contract：改名等同換一個新文案（後台編過的內容會被略過），
所以既有的 key 只增不改。命名慣例是「區段.用途」，區段就是後台的篩選分組。
花括號佔位符（`{n}`、`{title}`）由呼叫端以具名參數帶入，見 core.texts.site_text。

    key -> (位置說明, 預設文字)
"""

from .account_lifecycle_defaults import ACCOUNT_LIFECYCLE_SITE_TEXTS
from .billing_defaults import BILLING_SITE_TEXTS
from .catalog_defaults import CATALOG_SITE_TEXTS
from .cover_defaults import COVER_SITE_TEXTS
from .creator_experience_defaults import CREATOR_EXPERIENCE_DEFAULTS
from .discovery_experience_defaults import DISCOVERY_EXPERIENCE_DEFAULTS
from .editing_defaults import EDITING_UX_SITE_TEXTS
from .email_defaults import EMAIL_SITE_TEXTS
from .follow_defaults import DEFAULT_FOLLOW_SITE_TEXTS
from .generation_guard_defaults import GENERATION_GUARD_SITE_TEXTS
from .list_defaults import LIST_SITE_TEXTS
from .media_defaults import MEDIA_SITE_TEXTS
from .queue_defaults import QUEUE_SITE_TEXTS
from .reading_defaults import READING_SITE_TEXTS
from .reading_experience_defaults import READING_EXPERIENCE_DEFAULTS
from .reading_ticket_defaults import EXPRESS_SCENERY_TEXTS, READING_TICKET_TEXTS, TRAVEL_ALBUM_TEXTS
from .recap_defaults import RECAP_SITE_TEXTS
from .recovery_journey_defaults import RECOVERY_JOURNEY_TEXTS
from .sample_defaults import SAMPLE_SITE_TEXTS
from .schedule_defaults import SCHEDULE_SITE_TEXTS
from .security_defaults import SECURITY_SITE_TEXTS
from .story_defaults import STORY_TEXTS
from .studio_tools_defaults import STUDIO_TOOLS_TEXTS
from .writing_experience_defaults import WRITING_EXPERIENCE_DEFAULTS

DEFAULT_SITE_TEXTS = {
    # ── 生日與限制級閱讀 ──
    "auth.birth_date": ("註冊：生日欄位", "生日"),
    "account.birth_date": ("會員中心：生日欄位", "生日"),
    "auth.birth_date_help": ("註冊：生日說明", "請填寫真實生日；18 禁作品僅限年滿 20 歲會員瀏覽。"),
    "account.birth_date_help": ("會員中心：生日說明", "生日用於判斷限制級作品的瀏覽資格；填寫後如需更正，請聯絡管理員。"),
    "auth.birth_date_invalid": ("生日：格式錯誤", "請輸入有效日期。"),
    "auth.birth_date_future": ("生日：未來日期", "生日不能是未來日期。"),
    "account.complete_birth_date_title": ("補填生日：標題", "請先補填生日"),
    "account.birth_date_required": ("補填生日：說明", "為確認作品的瀏覽資格，請先填寫生日，再繼續使用網站。"),
    "account.birth_date_continue": ("補填生日：送出按鈕", "儲存並繼續"),
    "account.birth_date_saved": ("補填生日：完成提示", "生日已儲存。"),
    "age_restriction.kicker": ("年齡限制：小標", "限制級作品"),
    "age_restriction.title": ("年齡限制：標題", "此作品限年滿 20 歲瀏覽"),
    "age_restriction.message": ("年齡限制：共用訊息", "18 禁分類作品僅供已登入且年滿 20 歲的會員瀏覽。"),
    "age_restriction.login_note": ("年齡限制：尚未登入", "請先登入，以確認你的瀏覽資格。"),
    "age_restriction.underage_note": ("年齡限制：未滿年齡", "目前尚未符合瀏覽年齡，可以先看看其他分類的作品。"),
    # ── 導覽列 ──
    "nav.plans": ("導覽列：購買 credit", "購買 credit"),
    "nav.shelf": ("導覽列：公開書櫃", "公開書櫃"),
    "nav.library": ("導覽列：我的書櫃", "我的書櫃"),
    "nav.login": ("導覽列：登入", "登入"),
    "nav.register": ("導覽列：註冊", "註冊"),
    "nav.admin": ("導覽列：控制台（僅管理員可見）", "控制台"),
    "nav.logout": ("導覽列：登出", "登出"),

    # ── 全站外觀 ──
    "ui.theme_label": ("全站外觀：選單名稱", "外觀模式"),
    "ui.theme_auto": ("全站外觀：跟隨系統", "跟隨系統"),
    "ui.theme_light": ("全站外觀：淺色", "淺色"),
    "ui.theme_dark": ("全站外觀：深色", "深色"),

    # ── 維護頁 ──
    "maintenance.kicker": ("維護頁：頂部小標", "暫停服務"),
    "maintenance.title": ("維護頁：主標題", "網站維護中"),
    "maintenance.body": (
        "維護頁：說明",
        "我們正在整理書房，稍後再回來。若你是管理員，請直接登入以繼續使用。",
    ),
    "maintenance.login": ("維護頁：登入按鈕", "管理員登入"),
    "maintenance.no_permission": (
        "維護頁：已登入但無權限的提示",
        "目前登入的帳號沒有管理權限，維護期間暫時無法使用。",
    ),
    "maintenance.logout": ("維護頁：登出按鈕", "登出"),

    # ── AI 對話（右下角視窗）──
    "chat.launcher": ("對話：右下角按鈕（滑鼠提示與朗讀）", "問問 AI"),
    "chat.title": ("對話：視窗標題", "寫作助手"),
    "chat.new": ("對話：開新對話按鈕", "開新對話"),
    "chat.history": ("對話：歷史對話按鈕", "歷史對話"),
    "chat.close": ("對話：關閉按鈕", "關閉"),
    "chat.back": ("對話：從歷史清單返回", "返回對話"),
    "chat.delete": ("對話：刪除這則對話", "刪除"),
    "chat.delete_confirm": ("對話：刪除前的確認訊息", "刪除這則對話？刪掉之後就找不回來了。"),
    "chat.empty_title": ("對話：空白對話的招呼標題", "聊聊你正在寫的東西"),
    "chat.empty_body": (
        "對話：空白對話的說明",
        "構思、卡稿、取名、潤句都可以問。下面選一本自己的作品，AI 就看得到那本書的"
        "全局設定、角色、物件與各章提示，可以直接討論。這則對話裡的往來 AI 會一路記得；"
        "換到新對話就從頭開始，不會記得這裡說過什麼。",
    ),
    "chat.no_history": ("對話：還沒有任何歷史對話", "還沒有其他對話。"),
    "chat.placeholder": ("對話：輸入框提示文字", "想聊什麼？Enter 送出，Shift+Enter 換行"),
    "chat.send": ("對話：送出按鈕", "送出"),
    "chat.stop": ("對話：回覆中的停止按鈕", "停止"),
    "chat.model_label": ("對話：模型選單的朗讀名稱", "選擇模型"),
    "chat.book_label": ("對話：作品選單的朗讀名稱", "選擇要一起討論的作品"),
    "chat.book_none": ("對話：作品選單的「不帶作品」選項", "不帶作品"),
    "chat.book_empty": ("對話：書櫃還沒有任何作品時的選項", "書櫃還沒有作品"),
    "chat.book_attached": (
        "對話：已帶作品時的說明（{title} 為書名）",
        "AI 看得到《{title}》目前的設定",
    ),
    "chat.book_detached": ("對話：沒有帶作品時的說明", "AI 看不到你的作品"),
    "chat.book_missing": (
        "對話 API：指定的作品不存在或不屬於這個帳號",
        "找不到那本作品，可能已經被刪掉了；請重新選一本。",
    ),
    "chat.rate": ("對話：模型費率說明（{n} 為每千字 credits）", "{n} credits / 千字"),
    "chat.estimate": ("對話：單次預扣說明（{n} 為 credits）", "每則回覆預扣 {n} credits，依實際回覆字數多退少補"),
    "chat.thinking": ("對話：等待回覆時的狀態文字", "正在想…"),
    "chat.cost": ("對話：單則回覆的實扣標示（{n} 為 credits）", "扣 {n} credits"),
    "chat.disabled": ("對話 API：功能已關閉", "AI 對話目前未開放。"),
    "chat.busy": ("對話 API：同一則對話回覆中", "這則對話正在回覆中，請稍候。"),
    "chat.empty_message": ("對話 API：送出空白訊息", "請先輸入內容再送出。"),
    "chat.too_many": ("對話 API：對話則數已達上限（{n} 為上限）", "對話已達 {n} 則上限，請先刪掉幾則舊的。"),
    "chat.error_network": ("對話：連線中斷的提示", "連線中斷，請再試一次。"),

    # ── 首頁 ──
    "home.title": ("首頁：主標題", "你的構想，逐章成書。"),

    # ── 頁尾 ──
    "common.back_to_top": ("全站：回到頂部按鈕（滑鼠提示與朗讀）", "回到頂部"),
    "footer.copyright": ("頁尾：版權訊息", "綴章 Texere © 2026 — 逐章生成，如手民排字。"),
    "footer.terms": ("頁尾：服務條款", "服務條款"),
    "footer.privacy": ("頁尾：隱私權", "隱私權"),
    "footer.support": ("頁尾：支援", "支援"),
    "footer.nav_label": ("頁尾：導覽區名稱（螢幕閱讀器）", "頁尾導覽"),
    "footer.col_works": ("頁尾：作品欄標題", "作品"),
    "footer.col_wallet": ("頁尾：credit 儲值欄標題", "credit 儲值"),
    "footer.col_help": ("頁尾：幫助與條款欄標題", "幫助與條款"),

    # ── 公開書櫃 ──
    "shelf.kicker": ("公開書櫃：頂部小標", "公開書櫃"),
    "shelf.title": ("公開書櫃：主標題", "眾人的書，攤開在此。"),
    "shelf.lede": (
        "公開書櫃：主段落",
        "作者選擇公開的作品都會陳列在這裡，連載與完結並陳；點開任何一本，即可從第一章讀起。",
    ),
    "shelf.filter_all": ("公開書櫃：篩選「全部」", "全部"),
    "shelf.empty": ("公開書櫃：無作品時", "目前還沒有公開的作品。"),

    # ── 閱讀器 ──
    "reader.back": ("閱讀器：返回連結", "← 返回公開書櫃"),
    "reader.back_library": ("閱讀器：返回我的書櫃", "← 返回我的書櫃"),
    "reader.toc_title": ("閱讀目錄：左欄標題（閱讀器與瀏覽全文共用）", "目錄"),
    "reader.toc_collapse": ("閱讀目錄：收合按鈕（滑鼠提示）", "收合目錄"),
    "reader.toc_expand": ("閱讀目錄：展開按鈕（滑鼠提示）", "展開目錄"),
    "reader.prev": ("閱讀器：上一章", "← 上一章"),
    "reader.next": ("閱讀器：下一章", "下一章 →"),
    "reader.by": ("閱讀器：作者連接詞（{author} 著）", "著"),
    "reader.generated_by": ("閱讀器：生成模型連接詞（由 {model} 生成）", "由"),
    "reader.generated_suffix": ("閱讀器：生成模型後綴", "生成"),
    "reader.no_chapters": ("閱讀器：尚無章節", "這部作品還沒有已生成的章節。"),

    # ── 我的書櫃 ──
    "library.kicker": ("我的書櫃：頂部小標", "我的書櫃"),
    "library.title": ("我的書櫃：主標題", "案頭上的稿。"),
    "library.new_book": ("我的書櫃：新增按鈕", "＋ 新增小說本"),
    "library.continue": ("我的書櫃：繼續創作按鈕", "繼續創作"),
    "library.read": ("我的書櫃：閱讀按鈕", "閱讀"),
    "library.empty": ("我的書櫃：無作品時", "還沒有作品——立一本新書，寫下第一個提示吧。"),
    "library.drag_hint": ("我的書櫃：拖動排序提示（握把的滑鼠提示與下方說明）", "拖動左側握把可調整書櫃順序"),
    "library.order_saving": ("我的書櫃：排序儲存中", "儲存中…"),
    "library.order_saved": ("我的書櫃：排序已儲存", "順序已儲存"),
    "library.order_error": ("我的書櫃：排序儲存失敗", "順序沒有存成功，已還原；請重新整理再試。"),
    "library.balance_title": ("我的書櫃：餘額卡標題", "Credit 餘額"),
    "library.used_this_month": ("我的書櫃：累計已用", "累計已用"),
    "library.current_plan": ("我的書櫃：已購禮包", "已購禮包"),
    "library.topup": ("我的書櫃：購買 credit 按鈕", "購買 credit"),
    "library.credit_validity": ("我的書櫃：credit 效期", "Credit 效期"),
    "library.credit_permanent": ("我的書櫃：credit 永久有效", "永久有效"),
    "library.last_purchase": ("我的書櫃：最近購買禮包", "最近購買"),
    "library.usage_title": ("我的書櫃：用量紀錄標題", "用量紀錄"),
    "library.usage_time": ("我的書櫃：用量表－時間", "時間"),
    "library.usage_action": ("我的書櫃：用量表－項目", "項目"),
    "library.usage_model": ("我的書櫃：用量表－模型", "模型"),
    "library.usage_credits": ("我的書櫃：用量表－Credits", "Credits"),
    "library.usage_empty": ("我的書櫃：用量表無資料", "尚無任何紀錄。"),

    # ── 新增小說本 ──
    "newbook.back": ("新增小說：返回連結", "← 我的書櫃"),
    "newbook.kicker": ("新增小說：頂部小標", "新作"),
    "newbook.title": ("新增小說：主標題", "新增小說本"),
    "newbook.lede": (
        "新增小說：主段落",
        "先立下書名、分類與簡介；建立作品不扣 credit，之後在工作台補上提示並逐章生成時才依模型費率計費。",
    ),
    "newbook.field_title": ("新增小說：書名欄位", "書名"),
    "newbook.field_title_ph": ("新增小說：書名提示文字", "例如：霧海燈塔"),
    "newbook.field_genre": ("新增小說：分類欄位", "分類"),
    "newbook.field_blurb": ("新增小說：簡介欄位", "簡介 · 將顯示於書櫃卡片"),
    "newbook.field_prompt": ("新增小說：全局提示欄位", "全局提示 · 影響全書每一章"),
    "newbook.field_prompt_ph": (
        "新增小說：全局提示提示文字",
        "視角、主角、文風、禁則、每章篇幅與收尾方式…",
    ),
    "newbook.field_visibility": ("新增小說：公開狀態欄位", "公開狀態"),
    "newbook.public": ("新增小說：公開選項", "公開"),
    "newbook.private": ("新增小說：私人選項", "私人"),
    "newbook.submit": ("新增小說：建立按鈕", "建立作品"),
    "newbook.cancel": ("新增小說：取消按鈕", "取消"),

    # ── 創作工作台 ──
    "studio.back": ("工作台：返回連結", "← 我的書櫃"),
    "studio.my_work": ("工作台：左欄標題", "我的作品"),
    "studio.add_chapter": ("工作台：新增章節按鈕", "＋ 新增章節"),
    "studio.delete_chapter": ("工作台：刪除本章按鈕", "刪除本章"),
    "studio.delete_book": ("工作台：刪除小說本按鈕", "刪除小說本"),
    "studio.delete_book_hint": (
        "工作台：刪除小說本說明",
        "整本作品與所有章節、角色設定會被永久刪除，無法復原。",
    ),
    "studio.drag_hint": ("工作台：拖動排序提示（滑鼠提示）", "拖動可調整順序"),
    "studio.status_done": ("工作台：狀態－已生成", "已生成"),
    "studio.status_generating": ("工作台：狀態－生成中", "生成中"),
    "studio.status_draft": ("工作台：狀態－草稿", "草稿"),
    "studio.not_generated": ("工作台：章節未生成小字", "尚未生成"),
    "studio.words_suffix": ("工作台：字數單位", "字"),
    "studio.draft_estimate": ("工作台：草稿預估字樣（{n} 為字數）", "草稿 · 預估約 {n} 字"),
    "studio.empty_title": ("工作台：空章節標題", "本章尚未生成"),
    "studio.empty_body": ("工作台：空章節說明", "確認模型與本章提示後按下「生成本章」，或直接撰寫正文。"),
    "studio.generating_note": (
        "工作台：生成中狀態列（{model} 為模型名）",
        "{model} 生成中，依實際輸出字數計費…",
    ),
    "studio.regen": ("工作台：重新生成按鈕（{cost} 為費用）", "重新生成本章 · −{cost} credits"),
    "studio.next_chapter": ("工作台：續寫下一章按鈕", "續寫下一章 →"),
    "studio.edit_title": ("工作台：編輯章名按鈕", "編輯章名"),
    "studio.edit_content": ("工作台：編輯內文按鈕", "編輯內文"),
    "studio.edit_content_done": ("工作台：完成編輯按鈕", "完成編輯"),
    "studio.content_placeholder": (
        "工作台：內文編輯提示文字",
        "直接在這裡寫，或先讓 AI 生成再自己潤稿。按 Enter 換行就是新的一段。",
    ),
    "studio.content_saving": ("工作台：內文儲存中", "儲存中…"),
    "studio.content_saved": ("工作台：內文已儲存（{n} 為字數）", "已儲存 · {n} 字"),
    "studio.content_save_failed": (
        "工作台：內文儲存失敗",
        "儲存失敗，這次的修改沒有寫入，請稍後再試。",
    ),
    "studio.tab_settings": ("工作台：子選單－全局設定", "全局設定"),
    "studio.tab_characters": ("工作台：子選單－角色設定", "角色設定"),
    "studio.tab_props": ("工作台：子選單－物件設定", "物件設定"),
    "studio.tab_write": ("工作台：子選單－內文撰寫", "內文撰寫"),
    "studio.models_title": ("工作台：模型區標題", "模型"),
    "studio.book_extras_title": ("工作台：全局設定右欄－作品標籤與封面區標題", "作品展示"),
    "studio.global_prompt_title": ("工作台：全局提示區標題", "全局提示"),
    "studio.rate_unit": ("工作台：費率單位（cr / 千字）", "cr / 千字"),
    "studio.view_prompt": ("工作台：內文撰寫切換－本章提示詞", "本章提示詞"),
    "studio.view_content": ("工作台：內文撰寫切換－瀏覽內文", "瀏覽內文"),
    "studio.view_book": ("工作台：內文撰寫切換－瀏覽全文", "瀏覽全文"),
    "studio.book_loading": ("工作台：全文載入中", "載入中…"),
    "studio.book_meta": ("工作台：全文統計（{n} 章數、{words} 字數）", "{n} 章已生成 · {words} 字"),
    "studio.book_empty": ("工作台：全書尚無內容", "整本書還沒有任何已生成的內容。"),
    "studio.prompts_title": ("工作台：提示區標題", "提示"),
    "studio.details_title": ("工作台：提示詞細項區標題", "細項"),
    "studio.details_hint": ("工作台：提示詞細項說明", "一行一件事，寫進提示時會轉成「- 欄位: 內容」。欄位名可以改、可以刪、可以加；留白的欄位不會送出。開新作品時預先擺出哪幾列，可在後台的「提示詞預設欄位」設定。"),
    "studio.detail_label_ph": ("工作台：自訂欄位名提示文字", "欄位"),
    "studio.detail_value_ph": ("工作台：細項內容提示文字", "內容"),
    "studio.add_detail": ("工作台：新增細項按鈕", "＋ 新增一列"),
    "studio.remove_detail": ("工作台：刪除該列按鈕（滑鼠提示）", "刪除這一列"),
    "studio.supplement_title": ("工作台：補充內容區標題", "補充內容"),
    "studio.global_prompt_label": ("工作台：全局提示補充內容欄位", "補充內容 · 細項之外要交代的話"),
    "studio.chapter_prompt_label": ("工作台：本章提示補充內容欄位", "補充內容 · 細項之外要交代的話"),
    "studio.suggest_btn": ("工作台：AI 擬提示按鈕（{cost} 為費用）", "AI 擬提示 −{cost}"),
    "studio.suggest_btn_free": ("工作台：AI 擬提示按鈕（不顯示固定費用，依實際字數計費）", "AI 擬提示"),
    "studio.expand_btn": ("工作台：AI 補完提示按鈕（{cost} 為費用）", "AI 補完提示 −{cost}"),
    "studio.expand_btn_free": ("工作台：AI 補完提示按鈕（不顯示固定費用，依實際字數計費）", "AI 補完提示"),
    "studio.suggest_note": (
        "工作台：擬提示完成訊息（{cost} 為費用）",
        "已依全局設定與前章摘要擬出提示（−{cost} credits），可直接編修。",
    ),
    "studio.expand_note": (
        "工作台：補完提示完成訊息（{cost} 為費用）",
        "已依你寫下的方向補完提示（−{cost} credits），可直接編修。",
    ),
    "studio.cost_title": ("工作台：費用區標題", "費用"),
    "studio.cost_length": ("工作台：本章預估篇幅", "本章預估篇幅"),
    "studio.cost_length_value": ("工作台：預估篇幅值（{n} 為字數）", "約 {n} 字"),
    "studio.cost_rate": ("工作台：模型費率", "模型費率"),
    "studio.cost_balance": ("工作台：目前餘額", "目前餘額"),
    "studio.generate_btn": ("工作台：生成按鈕（{cost} 為費用）", "生成本章 · −{cost} credits"),
    "studio.generating_btn": ("工作台：生成中按鈕", "生成中…"),
    "studio.publish_title": ("工作台：出版區標題", "出版"),
    "studio.lead_title": ("工作台：主角區標題", "主角設定"),
    "studio.lead_hint": ("工作台：主角區說明", "一部作品只設一位主角。"),
    "studio.mains_title": ("工作台：角色設定區標題", "角色設定"),
    "studio.mains_hint": ("工作台：角色設定區說明", "配角、對手、關鍵人物——想加幾個都可以。"),
    "studio.add_lead": ("工作台：新增主角按鈕", "＋ 新增主角"),
    "studio.add_main": ("工作台：新增角色按鈕", "＋ 新增角色"),
    "studio.character_empty": (
        "工作台：還沒有角色時",
        "還沒有角色——新增一個，設定會接在全局提示後面一起送給模型。",
    ),
    "studio.lead_name": ("工作台：主角名欄位", "主角名"),
    "studio.main_name": ("工作台：角色名欄位", "角色名"),
    "studio.character_name_ph": ("工作台：角色名提示文字", "例如：沈晝"),
    "studio.character_summary": ("工作台：角色一句話欄位", "一句話簡介"),
    "studio.character_summary_ph": ("工作台：角色一句話提示文字", "一句話講清楚這個人是誰。"),
    "studio.character_chapters": (
        "工作台：角色出現的章節欄位",
        "出現的章節",
    ),
    "studio.character_chapters_hint": (
        "工作台：角色出現的章節說明",
        "只有勾選的章節會把這個角色的設定帶進提示。一章都沒勾表示全書都在。主角每一章都會帶，不必勾選。",
    ),
    "studio.character_chapters_empty": (
        "工作台：還沒有章節時的說明",
        "還沒有章節——先在「內文撰寫」新增一章。",
    ),
    "studio.character_profile": ("工作台：角色詳細設定補充內容欄位", "補充內容 · 細項之外要交代的話"),
    "studio.character_suggest_btn": ("工作台：AI 補完角色設定按鈕（{cost} 為費用）", "AI 補完提示 −{cost}"),
    "studio.character_suggest_btn_free": ("工作台：AI 補完角色設定按鈕（不顯示固定費用，依實際字數計費）", "AI 補完提示"),
    "studio.character_suggest_note": (
        "工作台：補完角色設定完成訊息（{cost} 為費用）",
        "已依你寫下的方向補完角色設定（−{cost} credits），可直接編修。",
    ),
    "studio.character_profile_ph": (
        "工作台：角色詳細設定提示文字",
        "年齡外貌、性格、來歷、說話方式、人際關係、禁忌…",
    ),
    "studio.character_ai_notes": (
        "工作台：角色 AI 註記欄位",
        "AI 註記",
    ),
    "studio.character_ai_notes_ph": (
        "工作台：角色 AI 註記提示文字",
        "角色隨劇情發生的狀態、關係、認知或目標變化…",
    ),
    "studio.character_ai_notes_updating": (
        "工作台：正在更新角色 AI 註記",
        "正在依本章內容更新角色 AI 註記…",
    ),
    "studio.character_delete": ("工作台：刪除角色按鈕", "刪除角色"),
    "studio.character_saving": ("工作台：角色儲存中", "儲存中…"),
    "studio.character_saved": ("工作台：角色已儲存", "已儲存"),
    "studio.character_pick": ("工作台：尚未選角色時的提示", "從角色清單挑一位，或新增一位。"),
    "studio.props_title": ("工作台：物件區標題", "物件設定"),
    "studio.props_hint": (
        "工作台：物件區說明",
        "房子、法器、信物、一座城——故事裡需要交代的東西都可以設一個。",
    ),
    "studio.add_prop": ("工作台：新增物件按鈕", "＋ 新增物件"),
    "studio.prop_empty": (
        "工作台：還沒有物件時",
        "還沒有物件——新增一個，勾選的章節在生成時會一起帶上它的設定。",
    ),
    "studio.prop_pick": ("工作台：尚未選物件時的提示", "從物件清單挑一個，或新增一個。"),
    "studio.prop_name": ("工作台：物件名欄位", "物件名"),
    "studio.prop_name_ph": ("工作台：物件名提示文字", "例如：霧海燈塔"),
    "studio.prop_summary": ("工作台：物件一句話欄位", "一句話簡介"),
    "studio.prop_summary_ph": ("工作台：物件一句話提示文字", "一句話講清楚這是什麼。"),
    "studio.prop_chapters": ("工作台：物件出現的章節欄位", "出現的章節"),
    "studio.prop_chapters_hint": (
        "工作台：物件出現的章節說明",
        "只有勾選的章節會把這個物件的設定帶進提示，「AI 補完提示」擬本章提示時也會一起看到。"
        "一章都沒勾表示全書都在。",
    ),
    "studio.prop_profile": ("工作台：物件詳細設定補充內容欄位", "補充內容 · 細項之外要交代的話"),
    "studio.prop_profile_ph": (
        "工作台：物件詳細設定提示文字",
        "外觀材質、所在位置、來歷、功能用途、限制或代價…",
    ),
    "studio.prop_delete": ("工作台：刪除物件按鈕", "刪除物件"),
    "studio.prop_saving": ("工作台：物件儲存中", "儲存中…"),
    "studio.prop_saved": ("工作台：物件已儲存", "已儲存"),
    "studio.prop_suggest_btn": ("工作台：AI 補完物件設定按鈕（{cost} 為費用）", "AI 補完提示 −{cost}"),
    "studio.prop_suggest_btn_free": ("工作台：AI 補完物件設定按鈕（不顯示固定費用，依實際字數計費）", "AI 補完提示"),
    "studio.prop_suggest_note": (
        "工作台：補完物件設定完成訊息（{cost} 為費用）",
        "已依你寫下的方向補完物件設定（−{cost} credits），可直接編修。",
    ),
    "studio.global_suggest_btn": ("工作台：AI 補完全局提示按鈕（{cost} 為費用）", "AI 補完提示 −{cost}"),
    "studio.global_suggest_btn_free": ("工作台：AI 補完全局提示按鈕（不顯示固定費用，依實際字數計費）", "AI 補完提示"),
    "studio.global_suggest_note": (
        "工作台：補完全局提示完成訊息（{cost} 為費用）",
        "已依你寫下的方向補完全局提示（−{cost} credits），可直接編修。",
    ),
    "studio.title_label": ("工作台：書名欄位", "書名"),
    "studio.genre_label": ("工作台：分類欄位", "分類"),
    "studio.blurb_label": ("工作台：簡介欄位", "簡介 · 顯示於書櫃卡片"),
    "studio.visibility_label": ("工作台：公開狀態欄位", "公開狀態"),
    "studio.public": ("工作台：公開", "公開"),
    "studio.private": ("工作台：私人", "私人"),
    "studio.serial_label": ("工作台：連載狀態欄位", "連載狀態"),
    "studio.serial": ("工作台：連載中", "連載中"),
    "studio.finished": ("工作台：已完結", "已完結"),
    "studio.public_note": (
        "工作台：公開狀態說明",
        "本作品目前公開，陳列於公開書櫃，任何人皆可閱讀已生成章節。",
    ),
    "studio.private_note": (
        "工作台：私人狀態說明",
        "本作品目前私人，僅你可見；隨時可切換公開上架。",
    ),

    # ── credit 禮包與計費 ──
    "plans.kicker": ("credit 禮包頁：頂部小標", "購買 credit 與計費"),
    "plans.title": ("credit 禮包頁：主標題", "補充 credit，繼續把故事寫下去。"),
    "plans.lede": (
        "credit 禮包頁：主段落",
        "每一次調用模型，依實際生成字數與模型費率扣除 credit。"
        "購買 credit 禮包後，所含 credit 會一次入帳且永久有效，不會定期補發，也不會過期。",
    ),
    "plans.purchase_rule": (
        "credit 禮包頁：購買間隔說明",
        "每項禮包的購買間隔由站方設定：間隔 N 天表示自上次成功購買起，滿 N 天後可再次購買；"
        "間隔 0 天表示每個帳號僅能購買一次。",
    ),
    "plans.popular": ("credit 禮包頁：推薦標籤", "推薦"),
    "plans.current": ("credit 禮包頁：已購買狀態", "已購買"),
    "plans.choose": ("credit 禮包頁：購買按鈕", "購買贊助禮包"),
    "plans.rates_title": ("credit 禮包頁：模型費率標題", "模型費率"),
    "plans.rates_model": ("credit 禮包頁：費率表－模型", "模型"),
    "plans.rates_vendor": ("credit 禮包頁：費率表－供應商", "供應商"),
    "plans.rates_per_k": ("credit 禮包頁：費率表－每千字", "每千字"),
    "plans.rates_empty": ("credit 禮包頁：沒有模型費率", "目前沒有可用的模型費率。"),
    "plans.packs_title": ("credit 禮包頁：禮包標題", "credit 禮包"),
    "plans.pack_unit": ("credit 禮包頁：credit 單位", "credits"),
    "plans.credit_permanent": ("credit 禮包頁：credit 效期", "一次性入帳 · 永久有效"),
    "plans.buy": ("credit 禮包頁：購買按鈕", "購買 credit 禮包"),
    "plans.claim_free": ("credit 禮包頁：免費領取按鈕", "免費領取"),
    "plans.bought": ("credit 禮包頁：等待再次購買按鈕", "已購買，等待再次購買"),
    "plans.bought_once": ("credit 禮包頁：每帳號限購一次且已購買", "每帳號限購一次 · 已購買"),
    "plans.next_eligible": ("credit 禮包頁：可再次購買時間（{date} 為時間）", "{date} 後可再次購買"),
    "plans.purchased": (
        "購買 credit 禮包：成功訊息（{pack} 為禮包名、{n} 為入帳點數）",
        "已購買「{pack}」，一次入帳 +{n} credits；credit 永久有效。",
    ),
    "plans.empty": ("credit 禮包頁：沒有禮包", "目前沒有可購買的 credit 禮包。"),
    "plans.payment_unavailable": ("credit 禮包頁：金流未啟用按鈕", "金流尚未啟用"),
    "plans.payment_unavailable_message": (
        "credit 禮包頁：拒絕未驗證付款訊息",
        "目前尚未啟用正式金流，這次沒有扣款，也沒有入帳 credits。",
    ),
    "plans.ecpay_stage_notice": (
        "credit 禮包頁：綠界測試環境提醒",
        "目前串接的是綠界測試環境，不會實際扣款。信用卡請用測試卡號 4311-9522-2222-2222，"
        "安全碼任意三碼、有效期限填未來的月份；若出現 3D 驗證，簡訊驗證碼為 1234。",
    ),

    # ── 付款訂單 ──
    "payment.checkout_title": ("前往付款頁：標題", "正在前往綠界付款…"),
    "payment.checkout_lede": (
        "前往付款頁：說明",
        "頁面沒有自動跳轉的話，請按下方按鈕。付款完成後會自動回到本站確認入帳。",
    ),
    "payment.checkout_button": ("前往付款頁：按鈕", "前往綠界付款"),
    "payment.view_order": ("前往付款頁：從上一頁回來時的按鈕", "查看訂單狀態"),
    "payment.stage_badge": ("付款相關頁：測試環境標示", "綠界測試環境・不會實際扣款"),
    "payment.order_kicker": ("訂單頁：頂部小標", "付款訂單"),
    "payment.order_title": ("訂單頁：主標題（{no} 為訂單編號）", "訂單 {no}"),
    "payment.pending_title": ("訂單頁：等待付款標題", "等待付款結果"),
    "payment.pending_body": (
        "訂單頁：等待付款說明",
        "如果你已經在綠界完成付款，入帳通常只要幾秒鐘，本頁會自動向綠界確認。"
        "還沒付款的話，這張訂單不會扣款；想重新購買請回 credit 禮包頁。",
    ),
    "payment.offline_title": ("訂單頁：待繳費標題", "請在期限內完成繳費"),
    "payment.offline_body": (
        "訂單頁：待繳費說明",
        "依下方資訊完成繳費後，綠界通知一到就會自動入帳，不必回到這一頁。",
    ),
    "payment.paid_title": ("訂單頁：已入帳標題", "付款成功，已入帳"),
    "payment.paid_body": (
        "訂單頁：已入帳說明（{n} 為點數）",
        "已為你入帳 {n} credits，一次入帳、永久有效。",
    ),
    "payment.failed_title": ("訂單頁：付款未完成標題", "付款沒有完成"),
    "payment.failed_body": (
        "訂單頁：付款未完成說明",
        "這筆付款沒有成功，沒有扣款，也沒有入帳 credits。可以回 credit 禮包頁重新購買。",
    ),
    "payment.review_title": ("訂單頁：待人工處理標題", "已收到付款，待客服處理"),
    "payment.review_body": (
        "訂單頁：待人工處理說明",
        "我們收到了這筆款項，但它無法自動入帳（例如同一個限購禮包重複付款）。"
        "客服會協助退款或處理，請保留這張訂單的編號。",
    ),
    "payment.query_unavailable": (
        "訂單頁：暫時無法查詢",
        "暫時無法向綠界確認付款狀態，稍後重新整理即可；付款成功的通知到達時也會自動入帳。",
    ),
    "payment.label_pack": ("訂單頁：credit 禮包", "credit 禮包"),
    "payment.label_item": ("付款訂單：項目欄位", "付款項目"),
    "payment.retired_topup_note": (
        "訂單頁：舊制儲值說明",
        "這是已停用的舊制儲值紀錄，只保留付款資訊供對帳；如有疑問請聯絡站方。",
    ),
    "payment.label_amount": ("訂單頁：金額", "金額"),
    "payment.label_credits": ("訂單頁：入帳 credits", "入帳 credits"),
    "payment.label_status": ("訂單頁：狀態", "狀態"),
    "payment.label_created": ("訂單頁：建立時間", "建立時間"),
    "payment.label_paid": ("訂單頁：入帳時間", "入帳時間"),
    "payment.label_payment_type": ("訂單頁：付款方式", "付款方式"),
    "payment.label_trade_no": ("訂單頁：綠界交易編號", "綠界交易編號"),
    "payment.label_bank": ("訂單頁：ATM 銀行代碼", "銀行代碼"),
    "payment.label_account": ("訂單頁：ATM 繳費帳號", "繳費帳號"),
    "payment.label_payment_no": ("訂單頁：超商繳費代碼", "繳費代碼"),
    "payment.label_barcode": ("訂單頁：條碼", "條碼"),
    "payment.label_expire": ("訂單頁：繳費期限", "繳費期限"),
    "payment.refresh": ("訂單頁：重新整理按鈕", "重新整理"),
    "payment.back_to_packs": ("訂單頁：回 credit 禮包按鈕", "回 credit 禮包"),
    "payment.to_account": ("訂單頁：前往會員中心按鈕", "會員中心"),
    "account.orders_title": ("會員中心：付款訂單區標題", "付款訂單"),
    "account.orders_empty": ("會員中心：沒有付款訂單", "還沒有付款訂單。"),
    "account.orders_note": (
        "會員中心：付款訂單範圍",
        "列出購買 credit 禮包的現金付款訂單，以及已停用的舊制儲值紀錄；每頁 10 筆，可翻頁查看較早的紀錄。",
    ),

    # ── 對話框 ──
    "dialog.insufficient_title": ("餘額不足對話框：標題", "餘額不足"),
    "dialog.insufficient_body": (
        "餘額不足對話框：內文（{balance} 為餘額）",
        "目前餘額 {balance} credits，不足以完成這次生成。你可以查看目前開放的 credit 禮包；"
        "購得的 credit 會一次入帳且永久有效。",
    ),
    "dialog.cancel": ("餘額不足對話框：取消按鈕", "取消"),
    "dialog.delete_title": ("刪除章節對話框：標題", "刪除本章？"),
    "dialog.delete_body": (
        "刪除章節對話框：內文（{chapter}／{title} 為章次章名）",
        "{chapter}〈{title}〉與其內文會被永久刪除，無法復原。之後的章節會自動往前遞補章次。",
    ),
    "dialog.delete_body_last": (
        "刪除章節對話框：內文（唯一的一章，{chapter}／{title} 為章次章名）",
        "{chapter}〈{title}〉與其內文會被永久刪除，無法復原。這是這本小說唯一的一章，"
        "刪除後會留下一章空白的第一章讓你重新開始。",
    ),
    "dialog.delete_confirm": ("刪除章節對話框：確定按鈕", "確定刪除"),
    "dialog.book_delete_title": ("刪除小說本對話框：標題", "刪除這本小說？"),
    "dialog.book_delete_body": (
        "刪除小說本對話框：內文（{title} 為書名）",
        "《{title}》與其所有章節內文、角色與物件設定會被永久刪除，無法復原。",
    ),
    "dialog.book_delete_confirm": ("刪除小說本對話框：確定按鈕", "確定刪除整本"),
    "dialog.character_delete_title": ("刪除角色對話框：標題", "刪除這個角色？"),
    "dialog.character_delete_body": (
        "刪除角色對話框：內文（{name} 為角色名）",
        "「{name}」與它的詳細設定會被永久刪除，往後生成也不再帶上這個角色。此操作無法復原。",
    ),
    "dialog.character_delete_confirm": ("刪除角色對話框：確定按鈕", "確定刪除"),
    "dialog.prop_delete_title": ("刪除物件對話框：標題", "刪除這個物件？"),
    "dialog.prop_delete_body": (
        "刪除物件對話框：內文（{name} 為物件名）",
        "「{name}」與它的詳細設定會被永久刪除，往後生成也不再帶上這個物件。此操作無法復原。",
    ),
    "dialog.prop_delete_confirm": ("刪除物件對話框：確定按鈕", "確定刪除"),
    "dialog.ai_fill_title": (
        "AI 補完對話框：標題",
        "AI 補完提示",
    ),
    "dialog.ai_fill_body": (
        "AI 補完對話框：說明",
        "可以留白直接送出——什麼都沒寫時，AI 會依已設定的角色與前後章節，自己判斷該往哪裡走並構思一份出來；還是「未命名」的章、「新角色」的角色卡，連名字也會一起取。想指定方向就寫在下面。目前的欄位只是給 AI 參考，它會依需要留、改名、合併或多加幾個，不適合切成欄位的寫到「補充內容」。你已經寫下的內容不會弄丟。",
    ),
    "dialog.ai_fill_confirm": (
        "AI 補完對話框：確定按鈕（{cost} 為費用）",
        "開始補完 · −{cost} credits",
    ),
    "dialog.ai_fill_confirm_free": (
        "AI 補完對話框：確定按鈕（不顯示固定費用，依實際字數計費）",
        "開始補完",
    ),
    "dialog.regen_title": ("重新生成對話框：標題", "重新生成本章"),
    "dialog.regen_body": (
        "重新生成對話框：說明",
        "本章現有的內文會被整段覆蓋。想在這次重寫加上什麼要求，寫在下面；"
        "留白就照原本的本章提示重寫。這段話只影響這一次，不會存進本章提示。",
    ),
    "dialog.regen_mode_rewrite": (
        "重新生成對話框：模式－重寫本章",
        "重寫本章",
    ),
    "dialog.regen_mode_expand": (
        "重新生成對話框：模式－延伸加長",
        "延伸加長",
    ),
    "dialog.regen_expand_hint": (
        "重新生成對話框：延伸加長說明（{n} 為目標字數）",
        "保留現有的劇情、對白與結尾，只補寫細節與描寫，把整章拉長到至少 {n} 字。想特別加強哪裡，寫在下面。",
    ),
    "errors.expand_empty": (
        "延伸加長：沒有內文",
        "這一章還沒有內文，沒有東西可以延伸。",
    ),
    "dialog.regen_placeholder": (
        "重新生成對話框：追加提示的提示文字",
        "例如：多一點對白、節奏再快一些、把結尾的懸念收得更明確。",
    ),
    "dialog.regen_confirm": (
        "重新生成對話框：確定按鈕（{cost} 為費用）", "確定重新生成 · −{cost} credits",
    ),

    # ── 登入／註冊 ──
    "auth.login_kicker": ("登入頁：頂部小標", "歡迎回來"),
    "auth.login_title": ("登入頁：主標題", "登入"),
    "auth.login_lede": ("登入頁：說明", "登入後接續閱讀、收藏與創作。"),
    "auth.username": ("登入／註冊：帳號欄位", "帳號"),
    "auth.password": ("登入／註冊：密碼欄位", "密碼"),
    "auth.login_btn": ("登入頁：登入按鈕", "登入"),
    "auth.login_error": ("登入頁：帳密錯誤訊息", "帳號或密碼不正確，請再試一次。"),
    "auth.to_register": ("登入頁：前往註冊", "還沒有帳號？註冊 →"),
    "auth.register_kicker": ("註冊頁：頂部小標", "加入綴章"),
    "auth.register_title": ("註冊頁：主標題", "註冊"),
    "auth.register_lede": (
        "註冊頁：說明",
        "建立帳號即可收藏、續讀與創作；首次註冊獲得 {n} credits，之後不會再次發放。",
    ),
    "auth.credit_note": ("註冊頁：credit 效期說明", "基礎 credit 與日後購買的禮包 credit 都永久有效，不會過期。"),
    "auth.email": ("註冊頁：Email 欄位", "Email"),
    "auth.pen_name": ("註冊頁：筆名欄位", "筆名 · 將顯示為作品作者"),
    "auth.password_confirm": ("註冊頁：確認密碼欄位", "確認密碼"),
    "auth.register_btn": ("註冊頁：建立帳號按鈕", "建立帳號"),
    "auth.invite_label": (
        "註冊頁：邀請碼欄位",
        "邀請碼",
    ),
    "auth.invite_hint": (
        "註冊頁：邀請碼說明",
        "目前為邀請制，請填入你收到的邀請碼。英文不分大小寫。",
    ),
    "auth.invite_placeholder": (
        "註冊頁：邀請碼提示文字",
        "例如：ABCD-2345",
    ),
    "auth.invite_invalid": (
        "註冊頁：邀請碼不存在",
        "查無這組邀請碼，請確認後再試一次。",
    ),
    "auth.invite_inactive": (
        "註冊頁：邀請碼已停用",
        "這組邀請碼已停用。",
    ),
    "auth.invite_not_started": (
        "註冊頁：邀請碼尚未生效",
        "這組邀請碼還沒開始生效。",
    ),
    "auth.invite_expired": (
        "註冊頁：邀請碼已過期",
        "這組邀請碼已經過期。",
    ),
    "auth.too_many_attempts": ("登入／註冊：連續失敗達上限", "嘗試次數過多，請 15 分鐘後再試。"),
    "auth.invite_exhausted": (
        "註冊頁：邀請碼已用完",
        "這組邀請碼的使用次數已經用完。",
    ),
    "auth.closed_title": (
        "註冊頁：禁止註冊時的標題",
        "目前暫停註冊",
    ),
    "auth.closed_body": (
        "註冊頁：禁止註冊時的說明",
        "綴章目前沒有開放新帳號註冊。已經有帳號的話，可以直接登入。",
    ),
    "auth.to_login": ("註冊頁：前往登入", "已有帳號？登入 →"),
    "auth.welcome_grant": (
        "註冊：一次性基礎 credit 入帳紀錄（{n} 為點數）",
        "註冊基礎 credit（一次性）+{n}",
    ),

    # ── 會員中心 ──
    "nav.account": ("導覽列：會員中心", "會員中心"),
    "account.kicker": ("會員中心：頂部小標", "會員中心"),
    "account.title": ("會員中心：主標題", "落款與印信。"),
    "account.lede": (
        "會員中心：說明",
        "筆名決定作品在公開書櫃上的署名；帳號與密碼則是你進出案頭的鑰匙。",
    ),
    "account.profile_title": ("會員中心：基本資料區標題", "基本資料"),
    "account.username": ("會員中心：帳號欄位", "帳號"),
    "account.username_note": ("會員中心：帳號說明", "帳號建立後不可更改。"),
    "account.email": ("會員中心：Email 欄位", "Email"),
    "account.pen_name": ("會員中心：筆名欄位", "筆名 · 將顯示為作品作者"),
    "account.pen_name_ph": ("會員中心：筆名提示文字", "留空則顯示帳號"),
    "account.save_profile": ("會員中心：儲存基本資料按鈕", "儲存基本資料"),
    "account.profile_saved": ("會員中心：基本資料儲存成功訊息", "基本資料已更新。"),
    "account.password_title": ("會員中心：修改密碼區標題", "修改密碼"),
    "account.old_password": ("會員中心：目前密碼欄位", "目前密碼"),
    "account.new_password": ("會員中心：新密碼欄位", "新密碼"),
    "account.new_password_confirm": ("會員中心：確認新密碼欄位", "確認新密碼"),
    "account.save_password": ("會員中心：更新密碼按鈕", "更新密碼"),
    "account.password_saved": ("會員中心：密碼更新成功訊息", "密碼已更新，下次請以新密碼登入。"),
    "account.summary_title": ("會員中心：帳號概況卡標題", "帳號概況"),
    "account.joined": ("會員中心：加入時間", "加入時間"),
    "account.plan": ("會員中心：credit 禮包購買次數", "已購禮包"),
    "account.plan_expires": ("會員中心：credit 效期", "Credit 效期"),
    "account.plan_no_expiry": ("會員中心：credit 永久有效", "永久有效"),
    "account.credit_validity": ("會員中心：credit 效期", "Credit 效期"),
    "account.purchase_unit": ("會員中心：已購禮包數（{n} 為數量）", "{n} 份"),
    "account.last_purchase": ("會員中心：最近購買禮包", "最近購買"),
    "account.balance": ("會員中心：credit 餘額", "credit 餘額"),
    "account.works": ("會員中心：作品數", "作品數"),
    "account.works_unit": ("會員中心：作品數單位（{n} 為數量）", "{n} 部"),
    "account.total_words": ("會員中心：累計字數", "累計生成"),
    "account.total_words_unit": ("會員中心：累計字數單位（{n} 為字數）", "{n} 字"),
    "account.email_taken": ("會員中心：Email 重複錯誤", "這個 Email 已經被其他帳號使用。"),

    # ── 共用作品標籤 ──
    "book.finished": ("作品標籤：已完結", "已完結"),
    "book.serial": ("作品標籤：連載中", "連載中"),
    "book.public": ("作品標籤：公開", "公開"),
    "book.private": ("作品標籤：私人", "私人"),
    "book.uncategorized": ("作品標籤：未分類", "未分類"),
    "book.chapter_count": ("作品卡片：章數（{n} 為章數）", "共 {n} 章"),
    "book.untitled": ("新章節預設章名", "未命名"),
    "book.duplicate": ("複製小說本：入口與對話框標題", "複製小說本"),
    "book.duplicate_body": (
        "複製小說本：確認說明（{title} 為原書名）",
        "將《{title}》複製為《{title}（副本）》，包含全局設定、全部章節與內文、提示詞、角色及物件設定。"
        "副本會設為私人作品，完成後直接開啟副本。",
    ),
    "book.duplicate_confirm": ("複製小說本：確認按鈕", "建立副本"),
    "book.duplicate_busy": ("複製小說本：處理中按鈕", "正在建立副本…"),
    "book.duplicate_error": ("複製小說本：失敗提示", "小說本未能複製，請稍後再試。"),
    "book.duplicate_save_error": (
        "複製小說本：尚有未儲存變更",
        "仍有變更未能儲存，尚未建立副本。請確認欄位內容與網路連線後再試。",
    ),
    "book.duplicate_generating": (
        "複製小說本：仍在生成或補完",
        "這本小說仍有內容正在生成或補完，請完成後再複製。",
    ),
    "character.untitled": ("新角色預設名稱", "新角色"),
    "prop.untitled": ("新物件預設名稱", "新物件"),
    "library.book_meta": ("我的書櫃：作品進度（{done} 章數、{words} 字數）", "{done} 章已生成 · {words} 字"),
    "library.plan_monthly": ("我的書櫃：已購禮包數（{n} 為數量）", "{n} 份"),

    # ── 計費單位 ──
    "plans.per_month": ("credit 禮包卡片：一次性售價單位", "一次性"),
    "plans.monthly_line": ("credit 禮包卡片：一次性 credit（{n} 為點數）", "一次獲得 {n} credits"),
    "plans.rate_cell": ("費率表：每千字（{n} 為費率）", "{n} cr"),
    "plans.current_until": (
        "credit 禮包卡片：再次購買時間（{date} 為可購買日）", "已購買 · {date} 後可再次購買",
    ),
    "plans.locked": ("credit 禮包卡片：目前不可購買", "目前無法購買"),
    "plans.switched": (
        "購買禮包：credit 已入帳（{plan} 禮包名、{n} 點數）",
        "已購買「{plan}」，一次入帳 +{n} credits；credit 永久有效。",
    ),
    "plans.switched_no_grant": (
        "購買禮包：尚未到再次購買日（{plan} 禮包名、{date} 可購買日）",
        "「{plan}」目前無法再次購買；請於 {date} 後再試。既有 credit 不受影響且永久有效。",
    ),
    "plans.locked_note": (
        "credit 禮包頁：購買間隔提示（{date} 為可購買日、{plan} 為禮包名）",
        "「{plan}」已購買；若此禮包設定購買間隔，需等到 {date} 後才能再次購買。",
    ),
    "plans.locked_error": (
        "購買禮包：尚未到再次購買日（{date} 為可購買日、{plan} 為禮包名）",
        "「{plan}」目前無法購買；可再次購買時間為 {date}。",
    ),

    # ── 系統與錯誤訊息 ──
    "errors.busy": ("生成 API：本章生成中", "本章正在生成中。"),
    "errors.no_model": ("生成 API：無啟用模型", "後台尚未設定任何啟用的模型。"),
    "errors.invalid_order": (
        "調整順序：清單對不上",
        "順序與現有清單對不上，請重新整理頁面後再試。",
    ),
    "errors.lead_exists": ("角色 API：已經有主角了", "一部作品只能有一位主角，請先把原本的主角改成一般角色。"),
    "errors.too_many_characters": ("角色 API：角色數上限（{n} 為上限）", "角色數已達上限（{n} 位）。"),
    "errors.too_many_props": ("物件 API：物件數上限（{n} 為上限）", "物件數已達上限（{n} 個）。"),
    "errors.llm_base_url_blocked": (
        "系統與錯誤訊息：OpenRouter 位址不在允許清單",
        "OpenRouter API 位址不在允許的主機清單，請至後台「全站設定」確認。",
    ),
    "errors.no_api_key": (
        "生成 API：未設定金鑰",
        "尚未設定 OpenRouter API Key，請至後台「全站設定」填入。",
    ),
    "gen.restored": ("生成失敗：已還原原有內容", "已還原本章原有內容，未扣點。"),
    "gen.partial_kept": ("生成失敗：保留片段", "已生成的片段保留為草稿，未扣點。"),
    "gen.no_charge": ("生成失敗：未扣點", "未扣點。"),
    "gen.reservation_closed": ("生成逾時：預扣已退回", "本次作業已逾時，預扣點數已退回。請重新送出。"),
    "gen.error_unexpected": ("生成失敗：未預期錯誤", "生成過程發生未預期的錯誤。"),
    "gen.error_empty": ("生成失敗：空白回應", "模型沒有回傳任何內容。"),
    "newbook.error_title": ("新增小說：書名必填錯誤", "請填寫書名。"),
    "csrf.kicker": ("CSRF 失效頁：頂部小標", "頁面已過期"),
    "csrf.title": ("CSRF 失效頁：主標題", "表單已過期，請重新送出"),
    "csrf.lede": (
        "CSRF 失效頁：主段落",
        "這頁的表單開著太久，或期間在另一個分頁重新登入過，安全權杖已經換新，"
        "所以這次送出沒有被接受——你的帳號沒有問題，剛才填的內容也沒有被儲存。"
        "請按下方按鈕重新開啟表單，重填一次再送出即可。",
    ),
    "csrf.retry": ("CSRF 失效頁：重試按鈕", "重新開啟表單"),
    "csrf.home": ("CSRF 失效頁：回首頁按鈕", "回首頁"),
    "js.err_suggest": ("前端：擬提示失敗", "擬提示失敗，請稍後再試。"),
    "js.err_network": ("前端：連線失敗", "連線失敗，請稍後再試。"),
    "js.err_generate": ("前端：生成失敗", "生成失敗，請重新整理頁面後再試。"),
    "js.err_stream": (
        "前端：串流中斷",
        "連線中斷：已生成的片段會保留為草稿，並依實際字數扣點。",
    ),

    # ── 交易紀錄文案 ──
    "tx.generate": ("交易紀錄：生成章節（{no}/{title} 為章次章名）", "生成 {no}〈{title}〉"),
    "tx.suggest": ("交易紀錄：AI 擬提示（{no} 為章次）", "AI 擬提示（{no}）"),
    "tx.global_suggest": ("交易紀錄：AI 補完全局提示（{title} 為書名）", "AI 補完全局提示（{title}）"),
    "tx.character_suggest": ("交易紀錄：AI 補完角色設定（{name} 為角色名）", "AI 補完角色設定（{name}）"),
    "tx.prop_suggest": ("交易紀錄：AI 補完物件設定（{name} 為物件名）", "AI 補完物件設定（{name}）"),
    "tx.chat": ("交易紀錄：AI 對話（{title} 為對話標題）", "AI 對話（{title}）"),
    "tx.topup": ("交易紀錄：購買贊助禮包（{n} 為點數）", "贊助禮包入帳 {n} credits"),
    "tx.plan_change": ("交易紀錄：購買 credit 禮包（{plan} 為禮包名）", "購買 credit 禮包：{plan}"),

    # ── 前台文案完整性補齊 ──
    "common.credit_unit": ("全站：獨立顯示的點數單位（會員摘要、書櫃用量、工作台餘額）", "credits"),
    "form.required": ("會員表單：必填錯誤（可用 {field}）", "這個欄位是必須的。"),
    "form.max_length": (
        "會員表單：長度上限錯誤（{limit_value}、{show_value}、{field}）",
        "請確認這個值至多包含 {limit_value} 個字元（目前為 {show_value} 個字元）。",
    ),
    "form.min_length": (
        "會員表單：長度下限錯誤（{limit_value}、{show_value}、{field}）",
        "請確認這個值至少包含 {limit_value} 個字元（目前為 {show_value} 個字元）。",
    ),
    "form.invalid": ("會員表單：一般格式錯誤（可用 {field}）", "請輸入有效的值。"),
    "form.null_character": ("會員表單：空字元錯誤", "不允許空字元。"),
    "auth.email_invalid": ("會員表單：Email 格式錯誤", "請輸入有效的電子郵件地址。"),
    "auth.email_taken": ("註冊表單：Email 重複", "這個 Email 已經註冊過了。"),
    "auth.username_invalid": ("註冊表單：帳號格式錯誤", "請輸入有效的使用者名稱。此值只能包含字母、數字和 @/./+/-/_ 字元。"),
    "auth.username_taken": ("註冊表單：帳號重複", "此使用者名稱已經存在。"),
    "auth.username_help": (
        "註冊表單：帳號說明（{max_length}）",
        "必填。長度為 {max_length} 個字或以下，僅限字母、數字和 @/./+/-/_。",
    ),
    "auth.pen_name_help": ("會員表單：筆名說明", "對外顯示的作者名，未填時顯示帳號。"),
    "auth.inactive": ("登入表單：帳戶停用", "這個帳戶未啟用"),
    "auth.password_confirm_help": ("會員表單：確認密碼說明", "輸入與之前相同的密碼以進行驗證。"),
    "auth.password_mismatch": ("會員表單：兩次密碼不一致", "輸入的兩個密碼不一致。"),
    "auth.password_incorrect": ("修改密碼：舊密碼錯誤", "你的舊密碼不正確。請重新輸入。"),
    "auth.password_too_short": ("會員表單：密碼太短（{min_length}）", "這個密碼過短。請至少使用 {min_length} 個字元。"),
    "auth.password_too_common": ("會員表單：密碼太常見", "這個密碼太普通。"),
    "auth.password_entirely_numeric": ("會員表單：密碼全是數字", "這個密碼全是數字。"),
    "auth.password_too_similar": ("會員表單：密碼與個人資訊太相近", "這個密碼與你的個人資訊太相近。"),
    "auth.password_help_similarity": ("會員表單：密碼個人資訊限制說明", "你的密碼不能與其他個人資訊太相近。"),
    "auth.password_help_length": ("會員表單：密碼長度限制說明（{min_length}）", "你的密碼必須包含至少 {min_length} 個字元。"),
    "auth.password_help_common": ("會員表單：常見密碼限制說明", "你不能使用常見的密碼。"),
    "auth.password_help_numeric": ("會員表單：數字密碼限制說明", "你的密碼不能全都是數字。"),
    "common.amount_twd": ("禮包／付款訂單：新台幣金額（{n} 已包含千分位）", "NT${n}"),
    "plans.price_free": ("禮包卡片：免費價格", "免費"),
    "plans.period_once": ("禮包卡片：終身限購一次", "每個帳號限購一次"),
    "plans.period_daily": ("禮包卡片：每日回購說明", "每天可購買一次（隔日 0 點重置）"),
    "plans.period_days": ("禮包卡片：多日回購說明（{n}）", "每 {n} 天可購買一次（0 點重置）"),
    "plans.sale_inactive": ("禮包卡片：停用狀態", "目前未啟用"),
    "plans.sale_not_started": ("禮包卡片：開賣時間（{at}）", "{at} 開始販售"),
    "plans.sale_ended": ("禮包卡片：停售狀態", "販售已結束"),
    "plans.sale_until": ("禮包卡片：販售截止時間（{at}）", "販售至 {at}"),
    "plans.sale_available": ("禮包卡片：販售中狀態", "販售中"),
    "plans.error_authentication_required": ("禮包購買錯誤：未登入", "請先登入再購買 credit 禮包。"),
    "plans.error_inactive": ("禮包購買錯誤：停用", "這個 credit 禮包目前未啟用。"),
    "plans.error_not_started": ("禮包購買錯誤：尚未開賣", "這個 credit 禮包尚未開始販售。"),
    "plans.error_ended": ("禮包購買錯誤：停售", "這個 credit 禮包已結束販售。"),
    "plans.error_already_purchased": ("禮包購買錯誤：終身限購", "每個帳號只能購買這個 credit 禮包一次。"),
    "plans.error_purchase_cooldown": ("禮包購買錯誤：回購冷卻", "尚未到這個 credit 禮包的再次購買時間。"),
    "plans.error_purchase_conflict": ("禮包購買錯誤：重複請求", "購買請求重複送出，這次沒有再次入帳。"),
    "plans.error_not_found": ("禮包購買錯誤：找不到禮包", "找不到這個 credit 禮包。"),
    "plans.error_payment_required": (
        "禮包購買錯誤：需要付款",
        "這個 credit 禮包需要付款，請按「購買 credit 禮包」前往綠界完成付款。",
    ),
    "plans.error_request_key_conflict": (
        "禮包購買錯誤：購買資料已更新",
        "購買資料已更新，請重新載入禮包頁後再試一次。",
    ),
    "plans.error_unavailable": ("禮包購買錯誤：其他不可購買原因", "目前無法購買這個 credit 禮包。"),
    "payment.status_pending": ("付款訂單：等待付款狀態", "等待付款"),
    "payment.status_paid": ("付款訂單：入帳完成狀態", "已付款入帳"),
    "payment.status_failed": ("付款訂單：付款失敗狀態", "付款未完成"),
    "payment.status_needs_review": ("付款訂單：人工處理狀態", "已付款・待人工處理"),
    "payment.item_name": ("綠界結帳：品名（{site_name}、{pack}）", "{site_name} 贊助禮包 {pack} x 1"),
    "payment.trade_desc": ("綠界結帳：交易描述（{site_name}）", "{site_name} 贊助禮包"),
    "tx.registration_default": ("交易紀錄：直接發放註冊禮的預設說明", "註冊禮：一次性基礎 credits"),
    "tx.payment_purchase": ("交易紀錄：金流禮包入帳（{pack}、{order}）", "購買贊助禮包：{pack}（訂單 {order}）"),
    "book.kicker": ("書櫃卡片：分類作者格式（{genre}、{author}）", "{genre} — {author}"),
    "book.chapter_number": ("章節顯示編號（{n} 中文、{number} 阿拉伯數字）", "第{n}章"),
    "book.copy_suffix": ("書籍副本：首份副本的標題後綴", "（副本）"),
    "book.copy_numbered_suffix": ("書籍副本：後續副本標題後綴（{n}）", "（副本 {n}）"),
    "chat.untitled": ("對話清單：尚未發言的對話標題", "新對話"),
    "errors.page_400_title": ("請求錯誤頁：標題", "無法處理這個請求"),
    "errors.page_400_body": ("請求錯誤頁：說明", "請回到原頁面，重新整理後再試一次。"),
    "errors.page_403_title": ("權限錯誤頁：標題", "無法開啟這個頁面"),
    "errors.page_403_body": ("權限錯誤頁：說明", "目前的帳號沒有執行這項操作的權限。"),
    "errors.page_404_title": ("找不到頁面：標題", "找不到這個頁面"),
    "errors.page_404_body": ("找不到頁面：說明", "內容可能已移除，或你沒有檢視權限。請回首頁繼續瀏覽。"),
    "errors.page_500_title": ("系統錯誤頁：標題", "網站暫時無法處理請求"),
    "errors.page_500_body": ("系統錯誤頁：說明", "請稍後再試；若問題持續，請聯絡網站管理員。"),
    "errors.page_home": ("共用錯誤頁：返回首頁按鈕", "回首頁"),
    "errors.llm_key_invalid": ("AI 服務：API 金鑰無效或過期（HTTP 401）", "OpenRouter API Key 無效或已過期，請至後台確認。"),
    "errors.llm_provider_credits": (
        "AI 服務：供應商帳戶額度不足（HTTP 402）",
        "OpenRouter 帳戶額度不足，請至 openrouter.ai 儲值。",
    ),
    "errors.llm_model_missing": ("AI 服務：找不到模型（HTTP 404）", "OpenRouter 找不到這個模型 ID，請至後台確認模型設定。"),
    "errors.llm_rate_limited": ("AI 服務：供應商流量限制（HTTP 429）", "OpenRouter 流量限制中，請稍後再試。"),
    "errors.llm_http": (
        "AI 服務：其他 HTTP 錯誤（{status} 為狀態碼、{detail} 為供應商原始說明）",
        "OpenRouter 回應錯誤（{status}）{detail}",
    ),
    "errors.llm_connection": ("AI 服務：無法連線（{error_type} 為連線錯誤類型）", "無法連線 OpenRouter：{error_type}"),
    "errors.llm_stream_format": ("AI 服務：串流回應格式異常", "OpenRouter 串流回應格式異常，請稍後再試。"),
    "errors.llm_stream_interrupted": ("AI 服務：供應商回報串流中斷（{detail} 為供應商原始說明）", "模型回應中斷：{detail}"),
    "errors.llm_stream_unknown": ("AI 服務：供應商回報串流中斷但未提供說明", "模型回應中斷：未知錯誤"),
    "errors.llm_stream_connection": (
        "AI 服務：串流連線中斷（{error_type} 為連線錯誤類型）",
        "OpenRouter 串流連線中斷：{error_type}",
    ),
    "errors.llm_response_format": ("AI 服務：完整回應格式異常", "OpenRouter 回應格式異常，請稍後再試。"),
    "errors.llm_empty_content": ("AI 服務：模型回應空白或無可用內容", "模型沒有回傳可用內容，請換個模型或稍後再試。"),
    "errors.llm_empty_fields": ("AI 服務：提示補完沒有可用欄位", "模型沒有回傳可用的欄位內容，請再試一次。"),
    'ui.shelf_collection': ('公開書櫃：作品區標題', '所有公開作品'),
    'ui.work_count': ('書櫃：目前列表作品數（{n}）', '{n} 部作品'),
    'ui.library_lede': ('我的書櫃：頁首說明', '收好每一個構想，從上次停下的地方繼續寫。'),
    'ui.newbook_guide_title': ('新增作品：側欄標題', '一個書名，就是故事的起點。'),
    'ui.newbook_guide_body': ('新增作品：側欄說明', '先留下最初的構想。世界觀、角色和章節，都可以進入工作台後慢慢補上。'),
    'ui.auth_story_title': ('登入與註冊：品牌敘事標題', '閱讀新故事，也寫下你的篇章。'),
    'ui.auth_story_body': ('登入與註冊：品牌敘事說明', '收藏喜歡的故事、接續閱讀，也為自己的創作留一個位置。'),
    'ui.skip_content': ('無障礙：跳過導覽連結', '跳至主要內容'),
    'ui.nav_label': ('導覽列：朗讀名稱', '主要導覽'),
    'ui.nav_menu': ('導覽列：手機選單按鈕', '選單'),
    'ui.resume_writing': ('首頁：回到最近作品按鈕', '繼續創作'),
    'ui.search_label': ('書櫃：搜尋欄位標籤', '搜尋作品名稱或簡介'),
    'ui.search_placeholder': ('書櫃：搜尋欄位提示', '搜尋作品名稱或簡介…'),
    'ui.search_submit': ('書櫃：搜尋按鈕', '搜尋'),
    'ui.search_clear': ('書櫃：清除搜尋文字按鈕', '清除搜尋'),
    'ui.search_reset': ('書櫃：重設所有篩選按鈕', '顯示全部作品'),
    'ui.genre_filter': ('公開書櫃：分類導覽朗讀名稱', '作品分類'),
    'ui.state_filter': ('我的書櫃：狀態篩選標籤', '作品狀態'),
    'ui.all_works': ('我的書櫃：全部狀態選項', '全部狀態'),
    'ui.filtered_results': ('我的書櫃：搜尋篩選提示', '篩選結果 · 顯示全部作品後可調整順序'),
    'ui.library_empty_results': ('書櫃：搜尋無結果說明', '沒有符合條件的作品'),
    'ui.library_start_hint': ('我的書櫃：首次創作引導', '先取一個書名，其他設定可以邊寫邊補。'),
    'ui.read_ready_hint': ('我的書櫃：尚無內文時的閱讀提示', '完成首章後即可閱讀'),
    'ui.order_up': ('我的書櫃：往上排序按鈕（{title}）', '將《{title}》往上移'),
    'ui.order_down': ('我的書櫃：往下排序按鈕（{title}）', '將《{title}》往下移'),
    'ui.order_hint': ('我的書櫃：排序操作提示', '用箭頭調整順序；電腦也可以拖曳左側握把。'),
    'ui.newbook_private': ('新增作品：隱私狀態說明', '新作品預設為私人，只有你能看見；準備好後再從工作台公開。'),
    'ui.newbook_blurb_hint': ('新增作品：簡介欄位提示', '用幾句話記下故事方向，也可以稍後再填。'),
    'ui.required': ('表單：必填標記', '必填'),
    'ui.optional': ('表單：選填標記', '選填'),
    'ui.studio_workspace': ('創作工作台：頁首位置名稱', '創作工作台'),
    'ui.studio_chapter_jump': ('創作工作台：章節切換欄位', '目前章節'),
    'ui.studio_nav_open': ('創作工作台：手機展開清單按鈕', '展開清單'),
    'ui.studio_nav_close': ('創作工作台：手機收合清單按鈕', '收合清單'),
    'ui.studio_save_ready': ('創作工作台：尚未修改的儲存提示', '修改會自動儲存'),
    'ui.studio_save_pending': ('創作工作台：等待自動儲存', '尚有修改，準備儲存…'),
    'ui.studio_save_saving': ('創作工作台：儲存請求進行中', '正在儲存…'),
    'ui.studio_save_saved': ('創作工作台：全部儲存完成', '所有修改已儲存'),
    'ui.studio_save_failed': ('創作工作台：儲存失敗提示', '部分修改尚未儲存，請重試'),
    'ui.studio_save_retry': ('創作工作台：重試未儲存修改按鈕', '重試儲存'),
    'ui.studio_model': ('創作工作台：目前模型捷徑（{model}）', '模型：{model}'),
    'ui.studio_cost_details': ('創作工作台：生成費用明細收合標題', '費用明細'),
    'ui.studio_danger': ('創作工作台：作品管理區標題', '副本與刪除'),
    'ui.studio_detail_name': ('創作工作台：提示細項名稱欄位標籤', '設定項目'),
    'ui.studio_detail_value': ('創作工作台：提示細項內容欄位標籤', '設定內容'),
    'ui.reader_controls': ('閱讀頁：閱讀設定區名稱', '閱讀設定'),
    'ui.reader_font_smaller': ('閱讀頁：縮小字級按鈕', '縮小字級'),
    'ui.reader_font_larger': ('閱讀頁：放大字級按鈕', '放大字級'),
    'ui.reader_progress': ('閱讀頁：目前章節進度（{current}、{total}）', '第 {current} / {total} 章'),
    'ui.account_error_summary': ('帳號表單：錯誤摘要標題', '請檢查以下欄位'),
    'ui.account_navigation': ('會員中心：區段導覽名稱', '會員中心區段'),
    'ui.account_profile_note': ('會員中心：基本資料說明', '調整 Email 與公開顯示的筆名。'),
    'ui.account_password_note': ('會員中心：密碼區說明', '更改密碼後，這個裝置會保持登入。'),
    'ui.account_password_setup': ('註冊：密碼欄位分組標題', '設定登入密碼'),
    'ui.plans_steps': ('禮包與付款：步驟導覽名稱', '購買流程'),
    'ui.plans_choose_step': ('禮包與付款：步驟一', '選擇禮包'),
    'ui.plans_pay_step': ('禮包與付款：步驟二', '完成付款'),
    'ui.plans_credit_step': ('禮包與付款：步驟三', '點數入帳'),
    'ui.payment_summary': ('付款訂單：明細區標題', '訂單明細'),
    'ui.payment_auto_refresh': ('付款訂單：自動更新提示（{n} 為秒數）', '此頁每 {n} 秒更新付款狀態，也可以按下方按鈕立即更新。'),
    'ui.payment_open_library': ('付款完成：主要操作', '回書櫃繼續創作'),
    'ui.chat_loading': ('AI 對話：載入狀態', '正在載入對話…'),
    'ui.chat_retry': ('AI 對話：載入失敗重試', '重新載入'),
    'ui.chat_keyboard_hint': ('AI 對話：鍵盤操作提示', 'Enter 送出 · Shift + Enter 換行'),
    'ui.chat_newer_messages': ('AI 對話：回到最新訊息按鈕', '查看最新回覆'),
    'ui.chat_send_pending': ('AI 對話：送出準備中', '正在準備對話…'),
    'ui.chat_streaming_hint': ('AI 對話：回覆中的輸入說明', '可先寫下一則訊息；按停止可中止目前回覆。'),
}

# 已由其他文案取代的歷史鍵保留預設與資料，避免舊版本讀取時斷掉。
# 後台會明確標示；若重新接回畫面，需同步移出此集合。
LEGACY_SITE_TEXT_KEYS = frozenset({
    "account.plan_expires",
    "newbook.field_prompt", "newbook.field_prompt_ph", "newbook.field_visibility",
    "newbook.private", "newbook.public",
    "dialog.ai_fill_confirm",
    "studio.character_suggest_btn", "studio.expand_btn", "studio.global_suggest_btn",
    "studio.prop_suggest_btn", "studio.suggest_btn",
    "plans.choose", "plans.current", "plans.current_until", "plans.locked_error",
    "plans.lede", "plans.ecpay_stage_notice", "plans.purchase_rule",
    "plans.locked_note", "plans.pack_unit", "plans.switched", "plans.switched_no_grant",
    "studio.prompts_title", "studio.publish_title", "studio.supplement_title",
    "tx.topup",
})


# 作者稿件下載與同瀏覽器續讀。
DEFAULT_SITE_TEXTS.update({'book.export_title': ('稿件匯出：標題', '匯出稿件'),
 'book.export_hint': ('稿件匯出：範圍說明', '下載目前所有章節的稿件，包含草稿；不包含提示詞、角色設定或帳務資料。'),
 'book.export_format': ('稿件匯出：格式欄位', '檔案格式'),
 'book.export_txt': ('稿件匯出：純文字格式', '純文字（TXT）'),
 'book.export_md': ('稿件匯出：Markdown 格式', 'Markdown（MD）'),
 'book.export_download': ('稿件匯出：下載按鈕', '下載稿件'),
 'book.export_busy': ('稿件匯出：處理中', '正在準備下載…'),
 'book.export_failed': ('稿件匯出：下載失敗', '稿件下載失敗，請稍後重試。'),
 'book.export_save_failed': ('稿件匯出：儲存失敗', '尚有修改未儲存，請完成儲存後再下載。'),
 'book.export_generating': ('稿件匯出：章節生成中', '章節正在生成，請完成後再下載稿件。'),
 'book.export_invalid_format': ('稿件匯出：格式錯誤', '請選擇 TXT、Markdown 或 Word 格式。'),
 'book.export_draft': ('稿件匯出：草稿標記', '草稿'),
 'book.export_empty': ('稿件匯出：空白章節', '本章尚無內文。'),
 'reader.resume_title': ('閱讀進度：標題', '閱讀進度'),
 'reader.resume_note': ('閱讀進度：儲存範圍', '閱讀位置只保存在此瀏覽器。'),
 'reader.resume_continue': ('閱讀進度：繼續按鈕', '繼續上次閱讀'),
 'reader.resume_clear': ('閱讀進度：清除按鈕', '清除此書進度'),
 'reader.resume_cleared': ('閱讀進度：清除完成', '已清除此書在這個瀏覽器的閱讀進度。'),
 'reader.resume_unavailable': ('閱讀進度：無法儲存', '此瀏覽器目前無法保存閱讀進度。')})

# 讀者探索、作者版本保護與 Word 稿件交付。
DEFAULT_SITE_TEXTS.update({
    "book.export_docx": ("稿件匯出：Word 格式", "Word（DOCX）"),
    "discovery.state": ("作品探索：完稿狀態", "作品狀態"),
    "discovery.all_states": ("作品探索：所有狀態", "所有狀態"),
    "discovery.sort": ("作品探索：排序", "排序方式"),
    "discovery.updated": ("作品探索：更新排序", "最近更新"),
    "discovery.newest": ("作品探索：建立排序", "最新作品"),
    "discovery.length": ("作品探索：字數排序", "字數最多"),
    "discovery.apply": ("作品探索：套用篩選", "套用篩選"),
    "discovery.search_help": ("作品探索：搜尋範圍", "搜尋書名、簡介或作者，搭配篩選找到下一部作品。"),
    "discovery.pagination": ("作品探索：分頁導航", "作品列表分頁"),
    "discovery.previous": ("作品探索：上一頁", "上一頁"),
    "discovery.next": ("作品探索：下一頁", "下一頁"),
    "discovery.page_label": ("作品探索：頁數連結（{n}）", "第 {n} 頁"),
    "revision.open": ("章節版本：開啟按鈕", "版本紀錄"),
    "revision.title": ("章節版本：標題", "章節版本紀錄"),
    "revision.help": ("章節版本：保存範圍", "自動保留最近 50 個不同的正文版本；還原前也會保存目前稿件。"),
    "revision.loading": ("章節版本：讀取中", "正在讀取版本…"),
    "revision.empty": ("章節版本：空白狀態", "尚無正文版本。開始撰寫或生成後會自動保存。"),
    "revision.preview": ("章節版本：預覽標題", "版本預覽"),
    "revision.select": ("章節版本：選擇提示", "選擇版本以查看正文"),
    "revision.confirm_label": ("章節版本：還原確認", "我已確認預覽，要以這個版本取代目前章名與正文。"),
    "revision.restore": ("章節版本：還原按鈕", "還原這個版本"),
    "revision.restoring": ("章節版本：還原中", "正在還原…"),
    "revision.close": ("章節版本：關閉按鈕", "關閉版本紀錄"),
    "revision.manual": ("章節版本：人工來源", "人工編輯"),
    "revision.ai": ("章節版本：生成來源", "AI 生成"),
    "revision.ai_partial": ("章節版本：部分生成來源", "AI 保留片段"),
    "revision.restore_source": ("章節版本：還原來源", "還原前後"),
    "revision.conflict": ("章節版本：內容衝突", "章節已在另一個分頁更新，請重新讀取版本後再確認。"),
    "revision.failed": ("章節版本：寫入失敗", "版本紀錄暫時無法儲存，原稿已保留。請稍後重試。"),
    "revision.load_failed": ("章節版本：讀取失敗", "無法讀取版本紀錄，請稍後重試。"),
    "revision.save_failed": ("章節版本：編輯未儲存", "目前編輯尚未儲存，請先重試儲存再操作版本。"),
    "revision.busy": ("章節版本：生成中", "章節正在生成，完成後才能還原版本。"),
})

DEFAULT_SITE_TEXTS.update({
    "reader_library.title": ("讀者書櫃：標題", "閱讀書櫃"),
    "reader_library.lede": ("讀者書櫃：說明", "收藏想讀的作品，換一部裝置也能接著讀。"),
    "reader_library.discover": ("讀者書櫃：探索入口", "探索公開作品"),
    "reader_library.tabs": ("讀者書櫃：分類導覽", "閱讀書櫃分類"),
    "reader_library.bookmarks_tab": ("讀者書櫃：收藏分類", "我的收藏"),
    "reader_library.recent_tab": ("讀者書櫃：最近閱讀分類", "最近閱讀"),
    "reader_library.add_bookmark": ("讀者書櫃：收藏按鈕", "收藏作品"),
    "reader_library.remove_bookmark": ("讀者書櫃：取消按鈕", "取消收藏"),
    "reader_library.remove_named": ("讀者書櫃：取消收藏標籤（{title}）", "取消收藏《{title}》"),
    "reader_library.save_login": ("讀者書櫃：登入提示", "登入後收藏"),
    "reader_library.bookmarked": ("讀者書櫃：收藏成功", "已加入閱讀書櫃。"),
    "reader_library.unbookmarked": ("讀者書櫃：取消成功", "已取消收藏。"),
    "reader_library.start_reading": ("讀者書櫃：閱讀入口", "開始閱讀"),
    "reader_library.chapter_progress": ("讀者書櫃：章節位置（{n}）", "本章閱讀位置 {n}%"),
    "reader_library.bookmarks_empty": ("讀者書櫃：收藏空白標題", "把想讀的故事，留在這裡。"),
    "reader_library.bookmarks_empty_body": ("讀者書櫃：收藏空白說明", "在作品閱讀頁點選「收藏作品」，就能加入你的閱讀書櫃。"),
    "reader_library.recent_empty": ("讀者書櫃：最近閱讀空白標題", "還沒有閱讀紀錄"),
    "reader_library.recent_empty_body": ("讀者書櫃：最近閱讀空白說明", "登入後閱讀並捲動正文，這裡會留下可跨裝置繼續的章節。"),
    "reader_library.sync_note": ("會員續讀：說明", "閱讀位置會同步到會員帳號，只有實際閱讀時才更新。"),
    "reader_library.sync_loading": ("會員續讀：讀取中", "正在讀取會員閱讀位置…"),
    "reader_library.sync_saving": ("會員續讀：同步中", "正在同步閱讀位置…"),
    "reader_library.sync_saved": ("會員續讀：同步完成", "閱讀位置已同步。"),
    "reader_library.sync_failed": ("會員續讀：同步失敗", "暫時無法同步；你仍可在這個瀏覽器繼續閱讀。"),
    "reader_library.sync_local": ("會員續讀：本機未同步", "這個瀏覽器的閱讀變更尚未同步。"),
    "reader_library.sync_cleared": ("會員續讀：清除同步完成", "已清除此作品在會員帳號中的閱讀位置。"),
    "reader_library.login_required": ("會員續讀：需要登入", "請先登入，再使用會員閱讀進度。"),
    "reader_library.invalid_bookmark": ("讀者書櫃：錯誤收藏狀態", "請選擇明確的收藏狀態。"),
    "reader_library.invalid_progress": ("會員續讀：錯誤進度", "閱讀位置格式不正確，請重新操作。"),
    "reader_library.method_not_allowed": ("會員續讀：錯誤操作", "此閱讀進度操作不支援這個 HTTP 方法。"),
})


# 小說平台首頁與作品資訊，後台可編輯。
PLATFORM_SITE_TEXTS = {'platform.nav_home': ('導覽：首頁', '首頁'),
 'platform.nav_discover': ('導覽：探索', '探索作品'),
 'platform.search': ('導覽：搜尋提示', '搜尋作品或作者'),
 'platform.creator': ('平台：創作入口', '創作中心'),
 'platform.hero_kicker': ('首頁：閱讀橫幅小標', 'READ A LITTLE  DREAM A LOT'),
 'platform.hero_title': ('首頁：閱讀橫幅標題', '翻開故事的另一面'),
 'platform.hero_body': ('首頁：閱讀橫幅說明', '在每一頁裡，遇見另一個世界。'),
 'platform.hero_read': ('首頁：閱讀橫幅入口', '找一本，開始閱讀'),
 'platform.finished_link': ('首頁：完結橫幅入口', '探索完結作品'),
 'platform.previous': ('首頁：書列上一組', '上一組作品'),
 'platform.next': ('首頁：書列下一組', '下一組作品'),
 'platform.choose_story': ('首頁：快速找書', '今天想讀什麼？'),
 'platform.authors': ('首頁：作者推薦', '認識故事的創作者'),
 'platform.authors_note': ('首頁：作者推薦依據', '來自最近更新與完結作品的作者。'),
 'platform.welcome': ('首頁：導讀提示', '從一段文字開始，找到想繼續讀的故事。'),
 'platform.updated_title': ('首頁：更新書列標題', '最近更新的故事'),
 'platform.updated_note': ('首頁：更新書列說明', '新的章節，新的相遇。'),
 'platform.more': ('平台：更多入口', '更多'),
 'platform.pick_label': ('首頁：單本焦點標籤', '本次閱讀焦點'),
 'platform.finished_title': ('首頁：完結書列標題', '完結故事，慢慢讀'),
 'platform.finished_note': ('首頁：完結書列說明', '從第一章，到故事的最後一頁。'),
 'platform.no_finished': ('首頁：完結書列空白', '還沒有公開的完結作品，先看看正在連載的故事。'),
 'platform.creator_body': ('首頁：創作邀請說明', '整理角色與世界設定，逐章寫下你的作品。'),
 'platform.creator_link': ('首頁：創作工作台入口', '前往創作工作台'),
 'platform.long_title': ('首頁：長篇列表標題', '值得慢慢讀的長篇'),
 'platform.long_note': ('首頁：長篇列表依據', '依已完成章節的累計字數排序。'),
 'catalog.word_count': ('作品卡：字數（{n}）', '{n} 字'),
 'ui.library_work_count': ('作者書櫃：目前筆數（{n}）', '目前顯示 {n} 部作品')}
DEFAULT_SITE_TEXTS.update(PLATFORM_SITE_TEXTS)


# 探索、閱讀設定及作品建立草稿，與 0051 的可編輯文案同步。
READING_FLOW_SITE_TEXTS = {
    "history.records_range": ("紀錄列表：目前範圍（{start}、{end}、{total}）", "第 {start}–{end} 筆，共 {total} 筆"),
    "history.pagination": ("紀錄列表：分頁導航", "紀錄列表分頁"),
    "reader.back_reading_library": ("閱讀：返回閱讀書櫃", "← 返回閱讀書櫃"),
    "discovery.filters_title": ("探索：篩選收合標題", "篩選與排序"),
    "discovery.remove_filter": ("探索：移除單一篩選（{label}）", "移除「{label}」篩選"),
    "reader.settings_title": ("閱讀：設定標題", "閱讀設定"),
    "reader.settings_font_size": ("閱讀：字級標籤", "字級"),
    "reader.settings_font": ("閱讀：字體標籤", "字體"),
    "reader.settings_font_serif": ("閱讀：明體選項", "明體"),
    "reader.settings_font_sans": ("閱讀：黑體選項", "黑體"),
    "reader.settings_line_height": ("閱讀：行距標籤", "行距"),
    "reader.settings_line_compact": ("閱讀：緊湊行距", "緊湊"),
    "reader.settings_line_comfortable": ("閱讀：舒適行距", "舒適"),
    "reader.settings_line_spacious": ("閱讀：寬鬆行距", "寬鬆"),
    "reader.settings_width": ("閱讀：行寬標籤", "行寬"),
    "reader.settings_width_standard": ("閱讀：標準行寬", "標準"),
    "reader.settings_width_focused": ("閱讀：集中行寬", "集中"),
    "reader.settings_width_wide": ("閱讀：寬版行寬", "寬版"),
    "reader.settings_reset": ("閱讀：重設偏好", "恢復預設"),
    "reader.settings_note": ("閱讀：偏好保存說明", "閱讀偏好會記在這個瀏覽器，切換章節也會保留。"),
    "reader.jump_label": ("閱讀：章節跳轉標籤", "跳至章節"),
    "reader.jump_go": ("閱讀：章節跳轉按鈕", "前往"),
    "ui.newbook_draft_available": ("新增作品：草稿提示", "這個分頁有尚未建立的草稿。"),
    "ui.newbook_draft_restore": ("新增作品：恢復草稿", "接續草稿"),
    "ui.newbook_draft_discard": ("新增作品：捨棄草稿", "捨棄草稿"),
    "ui.newbook_draft_saved": ("新增作品：暫存成功", "草稿已暫存於這個分頁，可在重新整理後接續。"),
    "ui.newbook_draft_unavailable": ("新增作品：無法暫存", "瀏覽器無法暫存草稿，離開前請先備份內容。"),
    "ui.newbook_draft_restored": ("新增作品：恢復完成", "已接續草稿，確認內容後即可建立作品。"),
    "ui.newbook_creating": ("新增作品：提交中", "建立中…"),
    "ui.newbook_preview_title": ("新增作品：預覽標題", "作品預覽"),
    "ui.newbook_preview_empty": ("新增作品：預覽空白書名", "你的故事書名"),
    "ui.newbook_blurb_count": ("新增作品：簡介字數（{n}）", "{n} 字"),
}
DEFAULT_SITE_TEXTS.update(READING_FLOW_SITE_TEXTS)

SEO_SITE_TEXTS = {
    "seo.default_description": ("SEO：網站預設摘要", "探索原創小說、閱讀連載與完結故事，和作者及讀者交流，也能整理角色與世界設定，開始自己的創作。"),
    "seo.home_title": ("SEO：首頁標題", "原創小說、連載閱讀與故事創作"),
    "seo.shelf_description": ("SEO：公開書櫃摘要", "探索公開的原創小說，依分類尋找連載、完結與免費故事，查看作者介紹與章節目錄。"),
    "seo.genre_title": ("SEO：分類頁標題（{genre}）", "{genre}小說｜公開書櫃"),
    "seo.book_description": ("SEO：無簡介作品摘要（{title}、{author}）", "閱讀 {author} 的《{title}》，查看作品介紹與已公開章節目錄。"),
    "seo.page_number": ("SEO：分頁標題（{n}）", "第 {n} 頁"),
    "seo.image_alt": ("SEO：分享圖片替代文字", "展開的書頁與交織的故事線"),
    "publication.overview": ("作品介紹：頁面名稱", "作品介紹"),
    "publication.start": ("作品介紹：開始閱讀", "從第一章開始閱讀"),
    "publication.synopsis": ("作品介紹：簡介標題", "故事簡介"),
    "publication.contents": ("作品介紹：目錄標題", "章節目錄"),
    "publication.updated": ("作品介紹：更新日期", "最近更新"),
    "publication.breadcrumb": ("作品介紹：麵包屑標籤", "目前位置"),
    "publication.length": ("作品介紹：字數標籤", "總字數"),
}
DEFAULT_SITE_TEXTS.update(SEO_SITE_TEXTS)

PROMPT_COMPOSER_SITE_TEXTS = {
    "dialog.ai_fill_summary": ("AI 補完：簡短說明", "寫下這次想補充的構想或要求，AI 會連同現有設定一起整理。留白也可以直接補完。"),
    "dialog.ai_fill_help_toggle": ("AI 補完：展開說明", "AI 會如何整理設定？"),
    "dialog.ai_fill_input_label": ("AI 補完：輸入標籤", "這次的構想與要求"),
    "dialog.ai_fill_input_help": ("AI 補完：輸入說明", "可分段描述情節、人物動機、語氣，以及希望保留或避免的內容。"),
    "dialog.ai_fill_long_placeholder": ("AI 補完：長文輸入提示", "想補充的情節或設定…\n\n希望保留的內容…\n\n希望避免的走向…"),
    "dialog.ai_fill_draft_tab": ("AI 補完：草稿保存範圍", "草稿只暫存於此瀏覽器分頁，送出前不會寫入作品設定。"),
    "dialog.ai_fill_save_close": ("AI 補完：保留並關閉", "保留草稿並關閉"),
    "dialog.ai_fill_close": ("AI 補完：關閉按鈕標籤", "關閉並保留草稿"),
    "dialog.ai_fill_focus_expand": ("AI 補完：專注模式按鈕", "專注編輯"),
    "dialog.ai_fill_focus_restore": ("AI 補完：退出專注模式", "返回一般檢視"),
    "dialog.ai_fill_count": ("AI 補完：字數（{count}、{limit}）", "{count} / {limit} 字"),
    "dialog.ai_fill_draft_saved": ("AI 補完：草稿暫存成功", "草稿已暫存於此分頁"),
    "dialog.ai_fill_draft_restored": ("AI 補完：恢復草稿", "已接續此對象的草稿"),
    "dialog.ai_fill_draft_memory": ("AI 補完：瀏覽器無法暫存", "目前只能在本頁保留，重新整理前請先複製備份。"),
    "dialog.ai_fill_draft_empty": ("AI 補完：空白草稿", "可留白，讓 AI 依現有設定構思"),
    "dialog.ai_fill_too_long": ("AI 補完：超過字數上限（{limit}）", "補完要求最多 {limit} 字，請精簡後再送出；輸入內容仍會保留。"),
    "dialog.ai_fill_busy": ("AI 補完：處理中提示", "AI 正在整理設定，請稍候。草稿會保留到補完成功。"),
    "dialog.ai_fill_reload": ("AI 補完：成功後畫面恢復提示", "補完已完成並儲存，但畫面未能更新。請重新整理讀取結果，無須再次補完。"),
    "dialog.ai_fill_target_global": ("AI 補完：全局對象（{title}）", "全局設定 · {title}"),
    "dialog.ai_fill_target_chapter": ("AI 補完：章節對象（{number}、{title}）", "{number} · {title}"),
    "dialog.ai_fill_target_character": ("AI 補完：角色對象（{name}）", "角色設定 · {name}"),
    "dialog.ai_fill_target_prop": ("AI 補完：物件對象（{name}）", "物件設定 · {name}"),
}
DEFAULT_SITE_TEXTS.update(PROMPT_COMPOSER_SITE_TEXTS)

PROMPT_IDEA_SITE_TEXTS = {
    "ideas.heading": ("AI 構想：標題", "給這段故事的構想"),
    "ideas.intro": ("AI 構想：說明", "依目前小說設定與相關正文提出 5 個方向。插入後可自行修改、組合，再一起補完。"),
    "ideas.loading": ("AI 構想：載入中", "正在閱讀故事脈絡並構思…你可以先寫下要求。"),
    "ideas.initial_cost": ("AI 構想：預扣費用（{cost}）", "取得構想最多 {cost} credits；每次重新構思另行計費。"),
    "ideas.cached": ("AI 構想：沿用建議", "已接續這一批構想，未再扣 credit。"),
    "ideas.no_ideas": ("AI 構想：空狀態", "構想會顯示在這裡，原本的要求可繼續編輯。"),
    "ideas.insert": ("AI 構想：插入按鈕", "插入構想"),
    "ideas.inserted": ("AI 構想：已插入", "已插入要求，可在輸入區調整文字。"),
    "ideas.reason": ("AI 構想：關聯標籤", "呼應目前設定"),
    "ideas.retry": ("AI 構想：重試連線", "重試取得結果"),
    "ideas.pending": ("AI 構想：尚在處理", "這批構想仍在處理，可繼續編輯或稍後查看結果。"),
    "ideas.check_result": ("AI 構想：查看結果", "查看結果"),
    "ideas.stale": ("AI 構想：故事已變更", "小說設定或模型已變更，請重新構思以取得符合最新內容的建議。"),
    "ideas.ready": ("AI 構想：完成（{count}）", "{count} 個構想，可選擇插入並調整"),
    "ideas.cost": ("AI 構想：本次費用（{cost}）", "本次 {cost} credits"),
    "ideas.too_long": ("AI 構想：插入超過上限", "插入後會超過字數上限，請先精簡要求；原稿仍會保留。"),
    "ideas.unavailable": ("AI 構想：無法插入", "目前無法插入，請完成輸入或等待補完結束。"),
    "ideas.request_invalid": ("AI 構想：請求格式錯誤", "構想請求格式不正確，請重新開啟補完介面。"),
    "ideas.busy": ("AI 構想：資料庫忙碌", "目前忙碌，請稍後重試取得結果；這次請求不會重複計費。"),
    "ideas.expired": ("AI 構想：處理逾時", "這批構想已逾時，預扣 credit 已退回。請重新構思。"),
    "ideas.failed": ("AI 構想：處理失敗", "未能完成這批構想，預扣 credit 已退回。輸入內容仍會保留。"),
    "ideas.connection": ("AI 構想：連線中斷", "連線中斷，尚未確認結果。請重試取得結果，不會重複計費。"),
    "ideas.invalid": ("AI 構想：無效模型回應", "模型未回傳五個完整的構想，預扣 credit 已退回。請重新構思。"),
    "tx.prompt_ideas": ("AI 構想：credit 流水（{scope}）", "AI 構想建議（{scope}）"),
}
DEFAULT_SITE_TEXTS.update(PROMPT_IDEA_SITE_TEXTS)
DEFAULT_SITE_TEXTS.update(BILLING_SITE_TEXTS)
DEFAULT_SITE_TEXTS.update(CATALOG_SITE_TEXTS)
DEFAULT_SITE_TEXTS.update(DEFAULT_FOLLOW_SITE_TEXTS)
DEFAULT_SITE_TEXTS.update(LIST_SITE_TEXTS)
DEFAULT_SITE_TEXTS.update(COVER_SITE_TEXTS)

# 閱讀頁鍵盤切換章節的提示（core.0059_reader_keyboard_text）。
READER_KEYBOARD_SITE_TEXTS = {
    "reader.keyboard_hint": ("閱讀：鍵盤切換章節提示", "鍵盤 ← → 可切換上一章／下一章。"),
}
DEFAULT_SITE_TEXTS.update(READER_KEYBOARD_SITE_TEXTS)

# 發布、明確付費構想與補值返回的介面文案。
TASK_DISCOVERY_SITE_TEXTS = {'ideas.idle': ('AI 構想：等待主動取得', '需要靈感時再取得 5 個構想，也可以直接寫要求並補完。'),
 'ideas.generate': ('AI 構想：明確付費取得（{cost}）', '取得 5 個構想・最多 {cost} credits'),
 'ideas.refresh_paid': ('AI 構想：明確付費重構（{cost}）', '重新構思・最多 {cost} credits'),
 'ideas.not_charged': ('AI 構想：確認未扣款', '未能取得構想，這次未扣款。輸入內容仍會保留。'),
 'ideas.refunded': ('AI 構想：確認已退款', '未能完成這批構想，預扣 credit 已退回。輸入內容仍會保留。'),
 'ideas.unconfirmed': ('AI 構想：扣款狀態未確認', '尚未確認構想結果與扣款狀態，請查看同批結果；原稿仍會保留。'),
 'publish.preview': ('發布：預覽按鈕', '預覽與發布'),
 'publish.unpublished': ('發布：未發布狀態', '僅作者可見的草稿'),
 'publish.published': ('發布：已有版本狀態', '已有發布版本；修改須重新預覽並發布'),
 'publish.help': ('發布：說明', '這是目前已儲存的草稿。確認發布後，讀者才會看到此版本；後續自動儲存不會改動發布版本。私人作品仍只限作者閱讀。'),
 'publish.loading': ('發布：載入中', '正在儲存並讀取預覽…'),
 'publish.failed': ('發布：失敗', '目前無法發布，請重新預覽後重試。草稿與原發布版本均已保留。'),
 'publish.save_failed': ('發布：儲存失敗', '草稿尚未儲存，請先完成儲存再預覽。'),
 'publish.busy': ('發布：生成中', '章節正在生成，請完成後再預覽與發布。'),
 'publish.success': ('發布：成功', '已發布此版本。後續編輯會保留為草稿。'),
 'publish.unchanged': ('發布：相同稿件', '此稿件已發布，無須再次發布。'),
 'publish.check': ('發布：明確確認', '我已檢查此預覽，確認提供給讀者。'),
 'publish.confirm': ('發布：確認按鈕', '確認發布'),
 'publish.submitting': ('發布：提交中', '正在發布…'),
 'publish.draft_export': ('發布：匯出說明', '下載的是作者目前草稿，可能與讀者看到的發布版本不同。'),
 'publish.draft_edit': ('發布：編輯說明', '此處編輯與 AI 生成皆保存為草稿；請另行預覽與發布。'),
 'task_return.studio_title': ('補值返回：創作標題', '返回原創作任務'),
 'task_return.studio_note': ('補值返回：創作說明', '付款確認、credit 入帳後即可返回原任務；返回後請再確認 AI 費率與執行。'),
 'task_return.back': ('補值返回：返回按鈕', '返回原任務'),
 'task_return.invalid': ('補值返回：來源失效', '原任務已失效或目前無法存取，請從書櫃重新開啟。'),
 'task_return.save_failed': ('補值返回：草稿無法暫存', '目前無法安全保留原任務，請先完成儲存並複製補完要求，再重試補值。'),
 'publish.empty': ('發布：空白草稿', '請先寫入章節內容，再預覽並發布。')}
DEFAULT_SITE_TEXTS.update(TASK_DISCOVERY_SITE_TEXTS)

ACCESSIBLE_DISCOVERY_SITE_TEXTS = {'studio.order_select': ('工作台排序：選擇', '選擇要移動的項目'), 'studio.order_up': ('工作台排序：上移', '上移'), 'studio.order_down': ('工作台排序：下移', '下移'), 'studio.order_saving': ('工作台排序：儲存中', '正在儲存順序…'), 'studio.order_saved': ('工作台排序：已儲存', '順序已儲存。'), 'studio.order_failed': ('工作台排序：失敗', '無法確認儲存結果，畫面已恢復原順序，請重新整理確認後再試。'), 'studio.scope_all': ('工作台出場：全部', '所有章節'), 'studio.scope_selected': ('工作台出場：指定（{n}）', '指定 {n} 章')}
DEFAULT_SITE_TEXTS.update(ACCESSIBLE_DISCOVERY_SITE_TEXTS)

RECOVERY_SITE_TEXTS = {'recovery.title': ('帳號找回：設定標題', '帳號備援碼'), 'recovery.forgot': ('帳號找回：入口', '忘記密碼'), 'recovery.code': ('帳號找回：碼欄位', '一次性備援碼'), 'recovery.help': ('帳號找回：說明', '輸入帳號與先前保存的一組備援碼，即可設定新密碼。每組碼只能使用一次。'), 'recovery.legacy': ('帳號找回：舊帳政策', '尚未設定備援碼或已遺失所有備援碼，請聯絡站方人工核身。請勿提供密碼或備援碼給他人。若仍能登入，可從會員中心設定備援碼。'), 'recovery.reset': ('帳號找回：重設', '重設密碼'), 'recovery.success': ('帳號找回：成功', '密碼已重設，此備援碼已失效。請使用新密碼登入。'), 'recovery.invalid': ('帳號找回：失敗', '無法重設密碼。請確認帳號、備援碼，或稍後再試。'), 'recovery.back_login': ('帳號找回：回登入', '返回登入'), 'recovery.back_account': ('帳號找回：回會員', '返回會員中心'), 'recovery.setup_help': ('帳號找回：設定說明', '先保存備援碼，忘記密碼時仍可找回原帳號、稿件與購買紀錄。請存於安全的離線位置或密碼管理工具。'), 'recovery.remaining': ('帳號找回：可用數（{n}）', '目前有 {n} 組可用備援碼。'), 'recovery.rotate_warning': ('帳號找回：換碼提醒', '產生新碼會立即使全部舊碼失效；一般修改密碼後也需要重新設定備援碼。此操作不會更動 credit 或購買紀錄。'), 'recovery.generate': ('帳號找回：產生', '確認密碼並產生 8 組新備援碼'), 'recovery.save_codes': ('帳號找回：保存標題', '請立即保存備援碼'), 'recovery.once': ('帳號找回：只顯示一次', '完整備援碼只在這次顯示，離開後無法再次查看。每組只能使用一次，請勿分享。')}
DEFAULT_SITE_TEXTS.update(RECOVERY_SITE_TEXTS)

JOURNEY_INBOX_SETTINGS_TEXTS = {'journey.resume': ('接續任務：區塊', '接著上次的故事'),
 'journey.read': ('接續任務：閱讀', '繼續閱讀'),
 'journey.find': ('接續任務：探索', '找故事'),
 'journey.create': ('接續任務：創作', '開始創作'),
 'inbox.title': ('整合收件匣：標題', '更新通知'),
 'inbox.help': ('整合收件匣：說明', '在這裡查看收藏作品與追蹤作者的新章節。開啟時會再次檢查權限；查看更新不等於章節已讀。'),
 'inbox.preferences': ('整合收件匣：偏好', '通知來源設定'),
 'inbox.updates': ('整合收件匣：作品更新', '作品更新'),
 'inbox.unread': ('整合收件匣：未讀', '尚未查看'),
 'inbox.open': ('整合收件匣：開啟', '查看並標為已讀'),
 'inbox.save': ('整合收件匣：儲存', '儲存通知設定'),
 'inbox.saved': ('整合收件匣：已儲存', '通知來源設定已儲存。'),
 'inbox.empty': ('整合收件匣：空狀態', '目前沒有尚未查看的更新。'),
 'inbox.limit': ('整合收件匣：範圍', '每頁顯示 20 部作品，關閉通知會保留原紀錄。'),
 'inbox.history': ('整合收件匣：歷史', '各來源歷史紀錄'),
 'inbox.busy': ('整合收件匣：忙碌', '目前無法標記，請稍後再試。'),
 'settings.history': ('AI 設定歷史：標題', 'AI 設定變更紀錄'),
 'settings.help': ('AI 設定歷史：說明',
                   '檢查 AI 補完與角色 AI 註記的設定變更，必要時撤回。每個對象保留最近 20 次補完；設定撤回不會退款，也不會改動章節正文或發布版本。'),
 'settings.preview': ('AI 設定歷史：預覽', '補完前後變更'),
 'settings.before': ('AI 設定歷史：前', '補完前'),
 'settings.after': ('AI 設定歷史：後', '補完後'),
 'settings.cost': ('AI 設定歷史：費用（{n}）', '此補完已使用 {n} credits。'),
 'settings.undo': ('AI 設定歷史：撤回', '確認撤回此設定變更'),
 'settings.undo_help': ('AI 設定歷史：撤回說明', '只還原這次補完影響的設定。已完成的 AI 呼叫維持原計費；後續若有其他編輯，系統會阻擋覆蓋。'),
 'settings.unavailable': ('AI 設定歷史：不可撤回', '目前無法撤回：設定已有後續變動、正在生成、對象已移除，或此筆已撤回。'),
 'settings.conflict': ('AI 設定歷史：衝突', '無法撤回：設定已有後續變更、對象正在生成或暫時忙碌。你的目前設定已保留，請重新檢查。'),
 'settings.restored': ('AI 設定歷史：已還原', '已撤回此設定變更；既有正文、發布版本及帳務均保留。'),
 'settings.undone': ('AI 設定歷史：已撤回', '已撤回'),
 'settings.view': ('AI 設定歷史：查看', '查看變更摘要'),
 'settings.no_diff': ('AI 設定歷史：無差異', '此補完沒有改變設定內容，計費仍依實際成功呼叫結算。'),
 'settings.empty_history': ('AI 設定歷史：空狀態', '尚無本次功能上線後的 AI 補完紀錄。既有設定維持原樣。'),
 'settings.back': ('AI 設定歷史：回工作台', '返回創作工作台'),
 'settings.field_global_prompt': ('AI 設定歷史：全局補充內容', '全局補充內容'),
 'settings.field_prompt': ('AI 設定歷史：本章提示', '本章提示'),
 'settings.field_profile': ('AI 設定歷史：補充內容', '補充內容'),
 'settings.field_name': ('AI 設定歷史：名稱', '名稱'),
 'settings.field_summary': ('AI 設定歷史：一句話簡介', '一句話簡介'),
 'settings.field_title': ('AI 設定歷史：章名', '章名'),
 'settings.field_details': ('AI 設定歷史：設定細項', '設定細項'),
 'settings.scope_book': ('AI 設定歷史：全局設定', '全局設定'),
 'settings.scope_chapter': ('AI 設定歷史：本章設定', '本章設定'),
 'settings.scope_character': ('AI 設定歷史：角色設定', '角色設定'),
 'settings.scope_prop': ('AI 設定歷史：物件設定', '物件設定'),
 'inbox.back': ('整合收件匣：返回', '← 返回更新通知')}
DEFAULT_SITE_TEXTS.update(JOURNEY_INBOX_SETTINGS_TEXTS)

DEFAULT_SITE_TEXTS.update({'settings.scope_notes': ('AI 設定歷史：角色註記', '角色 AI 註記'), 'settings.field_ai_notes': ('AI 設定歷史：AI 註記', 'AI 註記')})


# 編輯體驗（core.0065_editing_ux_texts）；新鍵加在 editing_defaults.py。
DEFAULT_SITE_TEXTS.update(EDITING_UX_SITE_TEXTS)
DEFAULT_SITE_TEXTS.update(RECOVERY_JOURNEY_TEXTS)

# 維運相關的錯誤文案：AI 生成名額已滿（core.concurrency）。
OPERATIONS_SITE_TEXTS = {
    "errors.ai_busy": ("AI 服務：全站生成名額已滿（HTTP 429）", "目前同時進行的 AI 任務較多，請稍候幾秒再試；這次沒有扣款。"),
    "errors.ai_busy_user": ("AI 服務：會員生成名額已滿（HTTP 429）", "你已有多個 AI 任務進行中，請等它們完成後再試；這次沒有扣款。"),
}
DEFAULT_SITE_TEXTS.update(OPERATIONS_SITE_TEXTS)
DEFAULT_SITE_TEXTS.update(RECAP_SITE_TEXTS)
DEFAULT_SITE_TEXTS.update(ACCOUNT_LIFECYCLE_SITE_TEXTS)
DEFAULT_SITE_TEXTS.update(EMAIL_SITE_TEXTS)
DEFAULT_SITE_TEXTS.update(SCHEDULE_SITE_TEXTS)
DEFAULT_SITE_TEXTS.update(MEDIA_SITE_TEXTS)
DEFAULT_SITE_TEXTS.update(SAMPLE_SITE_TEXTS)
DEFAULT_SITE_TEXTS.update(GENERATION_GUARD_SITE_TEXTS)
DEFAULT_SITE_TEXTS.update(READING_SITE_TEXTS)
DEFAULT_SITE_TEXTS.update(STORY_TEXTS)
DEFAULT_SITE_TEXTS.update(STUDIO_TOOLS_TEXTS)
DEFAULT_SITE_TEXTS.update(SECURITY_SITE_TEXTS)
DEFAULT_SITE_TEXTS.update(CREATOR_EXPERIENCE_DEFAULTS)
DEFAULT_SITE_TEXTS.update(DISCOVERY_EXPERIENCE_DEFAULTS)
DEFAULT_SITE_TEXTS.update(READING_EXPERIENCE_DEFAULTS)
DEFAULT_SITE_TEXTS.update(READING_TICKET_TEXTS)
DEFAULT_SITE_TEXTS.update(EXPRESS_SCENERY_TEXTS)
DEFAULT_SITE_TEXTS.update(TRAVEL_ALBUM_TEXTS)
DEFAULT_SITE_TEXTS.update(WRITING_EXPERIENCE_DEFAULTS)
DEFAULT_SITE_TEXTS.update(QUEUE_SITE_TEXTS)
