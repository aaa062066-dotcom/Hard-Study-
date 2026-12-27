const TELEGRAM_API = "https://api.telegram.org";

function json(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "content-type": "application/json; charset=utf-8" },
  });
}

function safeEqual(a, b) {
  if (typeof a !== "string" || typeof b !== "string") return false;
  const left = new TextEncoder().encode(a);
  const right = new TextEncoder().encode(b);
  if (left.length !== right.length) return false;
  let mismatch = 0;
  for (let i = 0; i < left.length; i++) mismatch |= left[i] ^ right[i];
  return mismatch === 0;
}

async function telegram(env, method, payload) {
  if (!env.TELEGRAM_BOT_TOKEN) throw new Error("TELEGRAM_BOT_TOKEN is not configured");
  const response = await fetch(`${TELEGRAM_API}/bot${env.TELEGRAM_BOT_TOKEN}/${method}`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(payload),
  });
  const result = await response.json();
  if (!response.ok || !result.ok) {
    throw new Error(`Telegram API request failed: ${method} (${response.status}): ${result.description||"unknown error"}`);
  }
  return result.result;
}

async function sendMessage(env, chatId, text, replyMarkup) {
  const payload = { chat_id: chatId, text, disable_web_page_preview: true };
  if (replyMarkup) payload.reply_markup = replyMarkup;
  return telegram(env, "sendMessage", payload);
}

async function answerCallback(env, callbackId, text = "") {
  return telegram(env, "answerCallbackQuery", {
    callback_query_id: callbackId,
    ...(text ? { text } : {}),
  });
}

async function rememberUser(db,user){
 if(!user?.id)return;
 await db.prepare(
  `INSERT INTO hs_legacy_users(user_id,username,first_name,first_seen,last_seen)
   VALUES(?,?,?,datetime('now'),datetime('now'))
   ON CONFLICT(user_id) DO UPDATE SET username=excluded.username,first_name=excluded.first_name,last_seen=datetime('now')`,
 ).bind(String(user.id),(user.username||"").slice(0,100),(user.first_name||"").slice(0,160)).run();
}
async function isLegacyAdmin(db,userId){
 if(String(userId)===LEGACY_OWNER_ID)return true;
 const row=await db.prepare("SELECT 1 ok FROM hs_legacy_admins WHERE user_id=? LIMIT 1").bind(String(userId)).first();
 return Boolean(row);
}
async function logLegacyError(db,source,error){
 try{await db.prepare("INSERT INTO hs_legacy_errors(source,message,created_at) VALUES(?,?,datetime('now'))").bind(String(source).slice(0,120),String(error?.message||error||"Unknown error").slice(0,2000)).run();}catch(logError){console.error("Could not persist error log",logError?.message||"unknown");}
}
async function logLegacyAudit(db,actorId,action,details=""){
 await db.prepare("INSERT INTO hs_legacy_audit(actor_id,action,details,created_at) VALUES(?,?,?,datetime('now'))").bind(String(actorId),action,String(details).slice(0,1000)).run();
}
async function legacyFeatureEnabled(db,key){
 const row=await db.prepare("SELECT setting_value FROM hs_legacy_settings WHERE setting_key=?").bind(key).first();
 return row?.setting_value!=="0";
}
async function checkLegacyAccess(env,chatId,userId){
 const admin=await isLegacyAdmin(env.DB,userId);
 if(admin)return true;
 const user=await env.DB.prepare("SELECT is_blocked FROM hs_legacy_users WHERE user_id=?").bind(String(userId)).first();
 if(user&&Number(user.is_blocked)){await sendMessage(env,chatId,"🚫 تم تقييد استخدامك لهذا البوت.");return false;}
 const setting=await env.DB.prepare("SELECT setting_value FROM hs_legacy_settings WHERE setting_key='maintenance_mode'").first();
 if(setting?.setting_value==="1"){
  const msg=await env.DB.prepare("SELECT setting_value FROM hs_legacy_settings WHERE setting_key='maintenance_message'").first();
  await sendMessage(env,chatId,msg?.setting_value||"🛠 البوت في وضع الصيانة حالياً.");return false;
 }
 return true;
}
function commandOf(text = "") {
  const trimmed = text.trim();
  const match = trimmed.match(/^\/([a-z0-9_]+)(?:@\w+)?(?:\s+([\s\S]*))?$/i);
  return match ? { command: match[1].toLowerCase(), argument: (match[2] || "").trim() } : null;
}

async function listTasks(env, chatId, userId) {
  const result = await env.DB.prepare(
    "SELECT id, title, due_text FROM hs_tasks WHERE telegram_user_id = ? AND is_done = 0 ORDER BY id DESC LIMIT 15",
  ).bind(String(userId)).all();

  if (!result.results.length) {
    await sendMessage(env, chatId, "📝 لا توجد مهام غير مكتملة حالياً.\n\nلإضافة مهمة أرسل:\n/add عنوان المهمة");
    return;
  }

  const lines = ["📝 مهامك غير المكتملة:"];
  const keyboard = [];
  for (const task of result.results) {
    lines.push(`• #${task.id}  ${task.title}${task.due_text ? ` | ${task.due_text}` : ""}`);
    keyboard.push([{ text: `✅ إكمال #${task.id}`, callback_data: `done:${task.id}` }]);
  }
  await sendMessage(env, chatId, lines.join("\n"), { inline_keyboard: keyboard });
}

const LEGACY_OWNER_ID = "1153829962";

// Read-only bridge for the imported FadeHost records. Never writes to legacy tables.
function normalizeDigits(value) { return String(value || "").replace(/[٠-٩]/g, d => "٠١٢٣٤٥٦٧٨٩".indexOf(d)).replace(/[۰-۹]/g,d=>"۰۱۲۳۴۵۶۷۸۹".indexOf(d)); }
const LEGACY_MONTHS={
 "يناير":1,"كانون الثاني":1,"فبراير":2,"شباط":2,"مارس":3,"آذار":3,"اذار":3,
 "ابريل":4,"أبريل":4,"نيسان":4,"مايو":5,"أيار":5,"ايار":5,"يونيو":6,"حزيران":6,
 "يوليو":7,"تموز":7,"أغسطس":8,"اغسطس":8,"آب":8,"اب":8,"سبتمبر":9,"أيلول":9,"ايلول":9,
 "أكتوبر":10,"اكتوبر":10,"تشرين الأول":10,"تشرين الاول":10,"نوفمبر":11,
 "تشرين الثاني":11,"ديسمبر":12,"كانون الأول":12,"كانون الاول":12,
 "january":1,"february":2,"march":3,"april":4,"may":5,"june":6,
 "july":7,"august":8,"september":9,"october":10,"november":11,"december":12
};
function nextLegacyDate(day,month,year){
 const now=baghdadDateText().split("-").map(Number),today=new Date(Date.UTC(now[0],now[1]-1,now[2]));
 let y=year?Number(year):now[0];
 let candidate=new Date(Date.UTC(y,Number(month)-1,Number(day)));
 if(!year&&candidate<today)candidate=new Date(Date.UTC(y+1,Number(month)-1,Number(day)));
 if(candidate.getUTCMonth()!==Number(month)-1||candidate.getUTCDate()!==Number(day))throw new Error("التاريخ غير صحيح.");
 return candidate.toISOString().slice(0,10);
}
function parseLegacyTaskInput(raw){
 let value=normalizeDigits(raw).trim();if(!value)throw new Error("اكتب عنوان المهمة أولاً.");
 let due="",span=null,parsed=null;
 const monthNames=Object.keys(LEGACY_MONTHS).sort((x,y)=>y.length-x.length).map(x=>x.replace(/[.*+?^$(){}|[\]\\]/g,"\\$&"));
 const alt=monthNames.join("|");
 let m=value.match(new RegExp("(?<![\\p{L}\\p{N}_])(?:(\\d{1,2})\\s*(?:من\\s+)?("+alt+")|("+alt+")\\s*(\\d{1,2})?)(?:\\s+(\\d{4}))?(?![\\p{L}\\p{N}_])","iu"));
 if(m){
  const day=Number(m[1]||m[4]||1),name=m[2]||m[3],month=LEGACY_MONTHS[name.toLowerCase()];
  parsed=nextLegacyDate(day,month,m[5]);span=[m.index,m.index+m[0].length];
 }else{
  let ord=value;
  const words={"الأول":"1","الاول":"1","الواحد":"1","واحد":"1","الثاني":"2","الثانية":"2","الثالث":"3","الثالثة":"3","الرابع":"4","الخامس":"5"};
  for(const [word,digit] of Object.entries(words))ord=ord.replace(new RegExp("((?:اليوم|يوم|الشهر|شهر)\\s*(?:رقم\\s*)?)"+word+"(?=\\s|$)","g"),"$1"+digit);
  const verbal=ord.match(/(?:(?:اليوم|يوم)\s*(?:رقم\s*)?(\d{1,2})\s*(?:الشهر|شهر)\s*(?:رقم\s*)?(\d{1,2})|(?:الشهر|شهر)\s*(?:رقم\s*)?(\d{1,2}))(?:\s*(?:لسنة|سنة)\s*(\d{4}))?/);
  const numeric=value.match(/(?<!\d)(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?!\d)|(?<!\d)(\d{1,2})[-/](\d{1,2})(?:[-/](\d{4}))?(?!\d)/);
  if(verbal){
   if(verbal[3])parsed=nextLegacyDate(1,Number(verbal[3]),verbal[4]);
   else parsed=nextLegacyDate(Number(verbal[1]),Number(verbal[2]),verbal[4]);
   span=[verbal.index,verbal.index+verbal[0].length];value=ord;
  }else if(numeric){
   if(numeric[1]){
    const y=Number(numeric[1]),mo=Number(numeric[2]),d=Number(numeric[3]),check=new Date(Date.UTC(y,mo-1,d));
    if(check.getUTCFullYear()!==y||check.getUTCMonth()!==mo-1||check.getUTCDate()!==d)throw new Error("التاريخ غير صحيح.");
    parsed=check.toISOString().slice(0,10);
   }else parsed=nextLegacyDate(Number(numeric[4]),Number(numeric[5]),numeric[6]);
   span=[numeric.index,numeric.index+numeric[0].length];
  }
 }
 if(span)value=value.slice(0,span[0])+" "+value.slice(span[1]);
 const timeMatch=parsed?value.match(/(?:الساعة\s*)?([01]?\d|2[0-3]):([0-5]\d)/):null;
 if(timeMatch){due=parsed+" "+String(timeMatch[1]).padStart(2,"0")+":"+timeMatch[2];value=value.replace(timeMatch[0]," ");}
 else if(parsed)due=parsed;
 let priorityMatch=value.match(/(?:الأهمية|أهمية|اهمية|priority)\s*[:=]?\s*([1-5])|⭐{1,5}/i);
 if(!priorityMatch&&parsed)priorityMatch=value.match(/(?:[/|،,;]\s*|\s+)([1-5])\s*$/);
 let priority=0;
 if(priorityMatch){const token=priorityMatch[0];priority=token.includes("⭐")?token.length:Number((token.match(/[1-5]/)||["0"])[0]);value=value.slice(0,priorityMatch.index)+" "+value.slice(priorityMatch.index+token.length);}
 const title=value.replace(/[/|،,;]+/g," ").replace(/\s+/g," ").trim().replace(/^[-_،,;:]+|[-_،,;:]+$/g,"");
 if(!title)throw new Error("اسم المهمة مطلوب.");
 return {title:title.slice(0,160),due,priority};
}

function baghdadDateText(){return new Intl.DateTimeFormat("en-CA",{timeZone:"Asia/Baghdad",year:"numeric",month:"2-digit",day:"2-digit"}).format(new Date());}
function validTaskDue(value){
 const m=String(value||"").match(/^(20\d{2})-(\d{2})-(\d{2})(?:\s+([01]\d|2[0-3]):[0-5]\d)?$/);
 if(!m)return false;
 const d=new Date(Date.UTC(Number(m[1]),Number(m[2])-1,Number(m[3])));
 return d.getUTCFullYear()===Number(m[1])&&d.getUTCMonth()===Number(m[2])-1&&d.getUTCDate()===Number(m[3]);
}
function taskFilterSql(filter){
 const map={all:"",open:" AND is_done=0",done:" AND is_done=1",overdue:" AND is_done=0 AND due_text<>'' AND substr(due_text,1,10) < ?",today:" AND is_done=0 AND substr(due_text,1,10) = ?",upcoming:" AND is_done=0 AND due_text<>'' AND substr(due_text,1,10) > ?",no_date:" AND is_done=0 AND due_text=''",no_priority:" AND priority=0"};
 if(map[filter]!==undefined)return map[filter];return /^priority:[1-5]$/.test(filter)?" AND priority=?":null;
}
async function moveLegacyPanelToBottom(env,chatId,userId){
 const panel=await env.DB.prepare("SELECT chat_id,message_id FROM hs_legacy_panel_messages WHERE user_id=?").bind(String(userId)).first();
 if(!panel)return;
 try{await telegram(env,"deleteMessage",{chat_id:panel.chat_id||chatId,message_id:panel.message_id});}catch(error){console.warn("Could not move task panel",error?.message||"unknown");}
 await env.DB.prepare("DELETE FROM hs_legacy_panel_messages WHERE user_id=?").bind(String(userId)).run();
}
async function sendOrEditRichPanel(env,chatId,userId,richMessage,replyMarkup){
 const existing=await env.DB.prepare("SELECT chat_id,message_id FROM hs_legacy_panel_messages WHERE user_id=?").bind(String(userId)).first();
 if(existing){
  try{
   await telegram(env,"editMessageText",{chat_id:existing.chat_id||chatId,message_id:existing.message_id,rich_message:richMessage,reply_markup:replyMarkup});
   return;
  }catch(error){
   const message=String(error.message||"").toLowerCase();
   if(message.includes("message is not modified"))return;
   if(!message.includes("message to edit not found")&&!message.includes("can't be edited")){
    await logLegacyError(env.DB,"rich_panel_edit",error);
    throw error;
   }
   console.warn("Rich task panel is no longer editable; sending a replacement",error?.message||"unknown");
  }
 }
 let sent;
 try{sent=await telegram(env,"sendRichMessage",{chat_id:chatId,rich_message:richMessage,reply_markup:replyMarkup});}
 catch(error){
  console.error("sendRichMessage unavailable; using plain fallback",error?.message||"unknown");
  const table=richMessage.blocks.find(x=>x.type==="table");
  const lines=table?.cells?.slice(1).map(row=>row.map(cell=>Array.isArray(cell.text)?cell.text.map(x=>x.button?.text||"").join(" "):cell.text||"").join(" | "))||["لا توجد مهام."];
  sent=await sendMessage(env,chatId,lines.join("\n"),replyMarkup);
 }
 await env.DB.prepare("INSERT INTO hs_legacy_panel_messages(user_id,chat_id,message_id,updated_at) VALUES(?,?,?,datetime('now')) ON CONFLICT(user_id) DO UPDATE SET chat_id=excluded.chat_id,message_id=excluded.message_id,updated_at=datetime('now')").bind(String(userId),String(chatId),sent.message_id).run();
}
function buildTaskRichMessage(tasks,{filterLabel="الكل",total=0,pending=0,search="",today=baghdadDateText(),notice=""}={}){
 const cells=[[
  {text:"المهمة",is_header:true,align:"right",valign:"middle"},
  {text:"الموعد",is_header:true,align:"center",valign:"middle"},
  {text:"الأهمية",is_header:true,align:"center",valign:"middle"},
  {text:"الإجراءات",is_header:true,align:"center",valign:"middle"}
 ]];
 const weekdays=["الأحد","الاثنين","الثلاثاء","الأربعاء","الخميس","الجمعة","السبت"];
 for(const task of tasks){
  const id=Number(task.id),done=Number(task.is_done)===1,priority=Math.max(0,Math.min(5,Number(task.priority)||0));
  const title=String(task.title||"").replace(/[\r\n]+/g," ").slice(0,120);
  const status=done?"✅":(task.due_text&&String(task.due_text).slice(0,10)<today?"🔴":"⏳");
  let due="بلا موعد";
  if(task.due_text){
   const date=String(task.due_text).slice(0,10),time=String(task.due_text).length>10?String(task.due_text).slice(11,16):"";
   const day=new Date(date+"T12:00:00Z").getUTCDay();
   due=(weekdays[day]||"")+" "+date+(time?" "+time:"");
  }
  const actions=[
   {type:"button",button:{text:done?"↩️":"✓",style:done?"primary":"success",callback_data:"legacy_toggle:"+id}},
   {type:"button",button:{text:"✏️",style:"primary",callback_data:"legacy_task_edit:"+id}},
   {type:"button",button:{text:"⏭️",style:"primary",callback_data:"legacy_task_postpone:"+id}},
   {type:"button",button:{text:"🔔",style:"link",callback_data:"legacy_reminders:"+id}},
   {type:"button",button:{text:"🗑️",style:"danger",callback_data:"legacy_delete:"+id}}
  ];
  cells.push([
   {text:status+" #"+id+"\n"+title,align:"right",valign:"middle"},
   {text:due,align:"center",valign:"middle"},
   {text:priority?"⭐".repeat(priority):"⚪",align:"center",valign:"middle"},
   {text:actions,align:"center",valign:"middle"}
  ]);
 }
 if(!tasks.length)cells.push([{text:"لا توجد مهام تطابق هذا العرض.",colspan:4,align:"center",valign:"middle"}]);
 return {is_rtl:true,blocks:[
  {type:"paragraph",text:"📝 قائمة المهام | "+filterLabel+" | المعروضة "+tasks.length+" من "+Number(total||0)+" | غير المكتملة: "+Number(pending||0)+(search?" | البحث: "+search:"")+(notice?"\n"+notice:"")},
  {type:"table",cells,is_bordered:true,is_striped:true,is_compact:true},
  {type:"paragraph",text:"✓ إكمال أو إعادة  ·  ✏️ تعديل  ·  ⏭️ تأجيل  ·  🔔 تذكير  ·  🗑️ حذف"}
 ]};
}
async function listLegacyTasks(env,chatId,userId,filter="all",search="",notice=""){
 const clause=taskFilterSql(filter);if(clause===null){await sendMessage(env,chatId,"تصنيف غير معروف. راجع /help.");return;}
 const binds=[String(userId)];if(["overdue","today","upcoming"].includes(filter))binds.push(baghdadDateText());if(filter.startsWith("priority:"))binds.push(Number(filter.split(":")[1]));
 let where=" WHERE user_id=?"+clause;
 const searchClause=search?" AND instr(lower(title),lower(?))>0":"";
 if(search)binds.push(search.slice(0,100));
 const count=await env.DB.prepare("SELECT COUNT(*) total FROM hs_legacy_tasks"+where+searchClause).bind(...binds).first();
 const pending=await env.DB.prepare("SELECT COUNT(*) total FROM hs_legacy_tasks WHERE user_id=? AND is_done=0").bind(String(userId)).first();
 let sql="SELECT id,title,due_text,priority,is_done FROM hs_legacy_tasks"+where+searchClause+" ORDER BY is_done,CASE WHEN due_text='' THEN 1 ELSE 0 END,due_text ASC,id DESC LIMIT 12";
 const r=await env.DB.prepare(sql).bind(...binds).all();
 const labels={all:"الكل",open:"غير مكتملة",done:"مكتملة",overdue:"متأخرة",today:"اليوم",upcoming:"القادمة",no_date:"بلا موعد",no_priority:"بلا أهمية"};
 const filterLabel=labels[filter]||(filter.startsWith("priority:")?"الأهمية "+filter.split(":")[1]:"الكل");
 const richMessage=buildTaskRichMessage(r.results,{filterLabel,total:count?.total||0,pending:pending?.total||0,search,notice});
 const keyboard=[
  [{text:"➕ إضافة مهمة",callback_data:"legacy_task_add"}],
  [{text:"⏳ غير مكتملة",callback_data:"legacy_filter:open"},{text:"📅 اليوم",callback_data:"legacy_filter:today"}],
  [{text:"🔴 المتأخرة",callback_data:"legacy_filter:overdue"},{text:"📆 القادمة",callback_data:"legacy_filter:upcoming"}],
  [{text:"✅ مكتملة",callback_data:"legacy_filter:done"},{text:"📭 بلا موعد",callback_data:"legacy_filter:no_date"}],
  [{text:"⚪ بلا أهمية",callback_data:"legacy_filter:no_priority"},{text:"⭐ أهمية 1",callback_data:"legacy_filter:priority:1"}],
  [{text:"⭐ أهمية 2",callback_data:"legacy_filter:priority:2"},{text:"⭐ أهمية 3",callback_data:"legacy_filter:priority:3"},{text:"⭐ أهمية 4",callback_data:"legacy_filter:priority:4"},{text:"⭐ أهمية 5",callback_data:"legacy_filter:priority:5"}],
  [{text:"🗂️ الكل",callback_data:"legacy_filter:all"},{text:"📊 الإحصائيات",callback_data:"legacy_stats"}]
 ];
 await sendOrEditRichPanel(env,chatId,userId,richMessage,{inline_keyboard:keyboard});
}
function parseReminderOffset(raw){
 const value=normalizeDigits(raw).trim().toLowerCase();
 const m=value.match(/(?:(\d+)\s*)?(دقيقة|دقائق|دقيقه|دقايق|minute|minutes|min|ساعة|ساعات|ساعه|hour|hours|hr|يوم|أيام|ايام|day|days|أسبوع|اسبوع|أسابيع|اسابيع|week|weeks|شهر|أشهر|اشهر|month|months|سنة|سنوات|year|years)/i);
 if(!m) return null;
 const n=Number(m[1]||1); if(!Number.isSafeInteger(n)||n<1) return null;
 const unit=m[2].toLowerCase();
 const factor=({"دقيقة":1,"دقائق":1,"دقيقه":1,"دقايق":1,"minute":1,"minutes":1,"min":1,
 "ساعة":60,"ساعات":60,"ساعه":60,"hour":60,"hours":60,"hr":60,
 "يوم":1440,"أيام":1440,"ايام":1440,"day":1440,"days":1440,
 "أسبوع":10080,"اسبوع":10080,"أسابيع":10080,"اسابيع":10080,"week":10080,"weeks":10080,
 "شهر":43200,"أشهر":43200,"اشهر":43200,"month":43200,"months":43200,
 "سنة":525600,"سنوات":525600,"year":525600,"years":525600})[unit];
 const total=n*factor; return Number.isSafeInteger(total)?total:null;
}
function zonedWallNow(timeZone="Asia/Baghdad",date=new Date()){
 const p=new Intl.DateTimeFormat("en-GB",{timeZone,year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",second:"2-digit",hourCycle:"h23"}).formatToParts(date);
 const v=Object.fromEntries(p.filter(x=>x.type!=="literal").map(x=>[x.type,x.value]));
 return v.year+"-"+v.month+"-"+v.day+" "+v.hour+":"+v.minute+":"+v.second;
}
function zonedWallEpoch(year,month,day,hour,minute,timeZone){
 const target=Date.UTC(year,month-1,day,hour,minute,0),format=new Intl.DateTimeFormat("en-GB",{timeZone,year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",second:"2-digit",hourCycle:"h23"});
 let guess=target;
 for(let i=0;i<5;i++){
  const p=Object.fromEntries(format.formatToParts(new Date(guess)).filter(x=>x.type!=="literal").map(x=>[x.type,Number(x.value)]));
  const represented=Date.UTC(p.year,p.month-1,p.day,p.hour,p.minute,p.second);
  guess+=target-represented;
 }
 const check=Object.fromEntries(format.formatToParts(new Date(guess)).filter(x=>x.type!=="literal").map(x=>[x.type,Number(x.value)]));
 if(check.year!==year||check.month!==month||check.day!==day||check.hour!==hour||check.minute!==minute)return null;
 return guess;
}
function reminderWallTime(dueText,offsetMinutes,defaultHour=9,timeZone="Asia/Baghdad"){
 const raw=String(dueText||"").trim(),m=raw.match(/^(20\d{2})-(\d{2})-(\d{2})(?:\s+([01]\d|2[0-3]):([0-5]\d))?$/);
 if(!m)return null;
 const y=Number(m[1]),mo=Number(m[2]),d=Number(m[3]),h=m[4]===undefined?Number(defaultHour):Number(m[4]),mi=Number(m[5]||0);
 if(!Number.isInteger(h)||h<0||h>23||!Number.isSafeInteger(Number(offsetMinutes))||Number(offsetMinutes)<0)return null;
 const check=new Date(Date.UTC(y,mo-1,d));
 if(check.getUTCFullYear()!==y||check.getUTCMonth()!==mo-1||check.getUTCDate()!==d)return null;
 let dueEpoch;
 try{dueEpoch=zonedWallEpoch(y,mo,d,h,mi,timeZone);}catch{return null;}
 if(dueEpoch===null||dueEpoch<Date.UTC(2000,0,1))return null;
 return zonedWallNow(timeZone,new Date(dueEpoch-Number(offsetMinutes)*60000));
}

async function showLegacyReminders(env,chatId,userId,taskId){
 const task=await env.DB.prepare("SELECT id,title,due_text,is_done FROM hs_legacy_tasks WHERE id=? AND user_id=?").bind(taskId,String(userId)).first();
 if(!task){await sendMessage(env,chatId,"لم أعثر على المهمة ضمن مهامك.");return;}
 const settings=await env.DB.prepare("SELECT id,offset_minutes,disable_notification FROM hs_legacy_task_reminder_settings WHERE task_id=? AND user_id=? ORDER BY offset_minutes").bind(taskId,String(userId)).all();
 const lines=["🔔 تذكيرات المهمة #"+taskId,task.title,"الموعد: "+(task.due_text||"بلا موعد"),""];
 const keyboard=[];
 if(settings.results.length){
  for(const x of settings.results){lines.push("• #"+x.id+" قبل "+x.offset_minutes+" دقيقة"+(Number(x.disable_notification)?" (صامت)":""));keyboard.push([{text:"🗑 حذف تذكير #"+x.id,callback_data:"legacy_reminder_del:"+taskId+":"+x.id}]);}
 }else lines.push("لا توجد تذكيرات مضبوطة.");
 if(!Number(task.is_done)&&task.due_text)keyboard.push([{text:"➕ إضافة تذكير",callback_data:"legacy_reminder_add:"+taskId}]);
 keyboard.push([{text:"⬅️ العودة للمهام",callback_data:"legacy_filter:all"}]);
 await sendMessage(env,chatId,lines.join("\n"),{inline_keyboard:keyboard});
}
async function reminderRuntimeConfig(env){
 const rows=await env.DB.prepare("SELECT setting_key,setting_value FROM hs_legacy_settings WHERE setting_key IN ('timezone','default_reminder_hour')").all();
 const values=Object.fromEntries(rows.results.map(x=>[x.setting_key,x.setting_value]));
 let timeZone=values.timezone||"Asia/Baghdad";
 try{new Intl.DateTimeFormat("en-US",{timeZone}).format(new Date());}catch{timeZone="Asia/Baghdad";}
 const parsedHour=Number(values.default_reminder_hour??9);
 const defaultHour=Number.isInteger(parsedHour)&&parsedHour>=0&&parsedHour<=23?parsedHour:9;
 return {timeZone,defaultHour};
}
async function syncLegacyReminderQueue(env,config){
 const now=zonedWallNow(config.timeZone);
 const rows=await env.DB.prepare("SELECT s.id setting_id,s.task_id,s.user_id,s.offset_minutes,t.due_text FROM hs_legacy_task_reminder_settings s JOIN hs_legacy_tasks t ON t.id=s.task_id WHERE t.is_done=0 AND t.due_text<>'' ORDER BY s.id").all();
 let added=0;
 for(const r of rows.results){
  const remindAt=reminderWallTime(r.due_text,r.offset_minutes,config.defaultHour,config.timeZone);
  if(!remindAt){
   await env.DB.prepare("DELETE FROM hs_legacy_task_reminder_queue WHERE setting_id=? AND user_id=? AND sent_at=''").bind(r.setting_id,r.user_id).run();
   continue;
  }
  await env.DB.prepare("DELETE FROM hs_legacy_task_reminder_queue WHERE setting_id=? AND user_id=? AND sent_at='' AND remind_at<>?").bind(r.setting_id,r.user_id,remindAt).run();
  if(remindAt<=now)continue;
  const ins=await env.DB.prepare("INSERT OR IGNORE INTO hs_legacy_task_reminder_queue (setting_id,task_id,user_id,remind_at,sent_at,last_attempt_at,attempts) SELECT ?,?,?,?,'','',0 WHERE NOT EXISTS (SELECT 1 FROM hs_legacy_task_reminder_queue WHERE setting_id=? AND task_id=? AND user_id=? AND remind_at=?)").bind(r.setting_id,r.task_id,r.user_id,remindAt,r.setting_id,r.task_id,r.user_id,remindAt).run();
  added+=Number(ins.meta.changes||0);
 }
 return added;
}
async function deliverLegacyReminders(env,config){
 const now=zonedWallNow(config.timeZone),retryBefore=new Date(Date.now()-10*60000);
 const retryWall=new Intl.DateTimeFormat("en-GB",{timeZone:config.timeZone,year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",second:"2-digit",hourCycle:"h23"}).formatToParts(retryBefore);
 const rp=Object.fromEntries(retryWall.filter(x=>x.type!=="literal").map(x=>[x.type,x.value]));
 const retry=rp.year+"-"+rp.month+"-"+rp.day+" "+rp.hour+":"+rp.minute+":"+rp.second;
 const candidates=await env.DB.prepare("SELECT q.id,q.task_id,q.user_id,q.setting_id,t.title,t.due_text,s.disable_notification FROM hs_legacy_task_reminder_queue q JOIN hs_legacy_task_reminder_settings s ON s.id=q.setting_id AND s.user_id=q.user_id JOIN hs_legacy_tasks t ON t.id=q.task_id AND t.user_id=q.user_id WHERE q.sent_at='' AND q.remind_at<=? AND t.is_done=0 AND (q.last_attempt_at='' OR q.last_attempt_at<=?) ORDER BY q.remind_at LIMIT 25").bind(now,retry).all();
 let sent=0;
 for(const q of candidates.results){
  const claim=await env.DB.prepare("UPDATE hs_legacy_task_reminder_queue SET last_attempt_at=?,attempts=attempts+1 WHERE id=? AND sent_at='' AND (last_attempt_at='' OR last_attempt_at<=?)").bind(now,q.id,retry).run();
  if(!claim.meta.changes)continue;
  try{
   await telegram(env,"sendMessage",{chat_id:q.user_id,text:"⏰ تذكير من قائمة المهام\n\n📌 المهمة: "+q.title+"\n📅 الموعد: "+String(q.due_text).slice(0,16)+"\n\nحان وقت التذكير الذي ضبطته.",disable_notification:Boolean(q.disable_notification),disable_web_page_preview:true});
   await env.DB.prepare("UPDATE hs_legacy_task_reminder_queue SET sent_at=? WHERE id=? AND sent_at=''").bind(now,q.id).run();sent++;
  }catch(error){console.error("Reminder delivery failed for queue row",q.id,error?.message||"unknown");}
 }
 return sent;
}
async function processLegacyReminders(env){
 await env.DB.prepare("DELETE FROM hs_legacy_task_sessions WHERE expires_at<=datetime('now')").run();
 await env.DB.prepare("DELETE FROM hs_legacy_admin_sessions WHERE expires_at<=datetime('now')").run();
 await env.DB.prepare("DELETE FROM hs_legacy_pdf_batch_files WHERE user_id NOT IN (SELECT user_id FROM hs_legacy_pdf_sessions WHERE operation IN ('pdf_merge','pdf_imagespdf') AND expires_at>datetime('now'))").run();
 await env.DB.prepare("DELETE FROM hs_legacy_upload_sessions WHERE expires_at<=datetime('now')").run();
 await env.DB.prepare("DELETE FROM hs_legacy_pdf_sessions WHERE expires_at<=datetime('now')").run();
 const config=await reminderRuntimeConfig(env);
 const added=await syncLegacyReminderQueue(env,config);
 const sent=await deliverLegacyReminders(env,config);
 return {added,sent};
}

async function startLegacyTaskInteraction(env,chatId,userId,taskId,action){
 const task=await env.DB.prepare("SELECT id,title,due_text,priority FROM hs_legacy_tasks WHERE id=? AND user_id=?").bind(taskId,String(userId)).first();
 if(!task){await sendMessage(env,chatId,"لم أعثر على المهمة ضمن مهامك.");return;}
 const step=action==="edit"?"title":"due";
 await env.DB.prepare("INSERT INTO hs_legacy_task_sessions(user_id,task_id,action,step,draft_title,draft_due,created_at,expires_at) VALUES(?,?,?,?,?,?,datetime('now'),datetime('now','+30 minutes')) ON CONFLICT(user_id) DO UPDATE SET task_id=excluded.task_id,action=excluded.action,step=excluded.step,draft_title=excluded.draft_title,draft_due=excluded.draft_due,created_at=datetime('now'),expires_at=datetime('now','+30 minutes')").bind(String(userId),taskId,action,step,task.title,task.due_text||"").run();
 if(action==="edit")await sendMessage(env,chatId,"✏️ تعديل المهمة #"+taskId+"\n\nالعنوان الحالي: "+task.title+"\nأرسل العنوان الجديد:");
 else await sendMessage(env,chatId,"⏭️ تأجيل المهمة #"+taskId+"\n\nموعدها الحالي: "+(task.due_text||"بلا موعد")+"\nأرسل التاريخ الجديد YYYY-MM-DD أو عدد الأيام:");
}
async function startLegacyTaskAdd(env,chatId,userId){
 await env.DB.prepare("INSERT INTO hs_legacy_task_sessions(user_id,task_id,action,step,draft_title,draft_due,created_at,expires_at) VALUES(?,0,'add','title','','',datetime('now'),datetime('now','+30 minutes')) ON CONFLICT(user_id) DO UPDATE SET task_id=0,action='add',step='title',draft_title='',draft_due='',created_at=datetime('now'),expires_at=datetime('now','+30 minutes')").bind(String(userId)).run();
 await sendMessage(env,chatId,"➕ إضافة مهمة جديدة\n\nأرسل عنوان المهمة:");
}
async function handleLegacyTaskInteractionMessage(env,message){
 const userId=String(message.from.id),chatId=message.chat.id,text=String(message.text||"").trim();
 if(!await legacyFeatureEnabled(env.DB,"feature_tasks")){await env.DB.prepare("DELETE FROM hs_legacy_task_sessions WHERE user_id=?").bind(userId).run();await sendMessage(env,chatId,"مدير المهام متوقف مؤقتًا من الإدارة.");return true;}
 const session=await env.DB.prepare("SELECT task_id,action,step,draft_title,draft_due FROM hs_legacy_task_sessions WHERE user_id=? AND expires_at>datetime('now')").bind(userId).first();
 if(!session){
  await env.DB.prepare("DELETE FROM hs_legacy_task_sessions WHERE user_id=? AND expires_at<=datetime('now')").bind(userId).run();
  return false;
 }
 const command=commandOf(text);
 if(command?.command==="cancel"){
  await env.DB.prepare("DELETE FROM hs_legacy_task_sessions WHERE user_id=?").bind(userId).run();
  await sendMessage(env,chatId,"تم إلغاء العملية.");
  return true;
 }
 if(command)return false;
 const id=Number(session.task_id);
 if(session.action==="add"){
  if(session.step==="title"){
   if(!text||text.length>160){await sendMessage(env,chatId,"عنوان المهمة مطلوب وبحد أقصى 160 حرفًا.");return true;}
   await env.DB.prepare("UPDATE hs_legacy_task_sessions SET draft_title=?,step='due',expires_at=datetime('now','+30 minutes') WHERE user_id=?").bind(text,userId).run();
   await sendMessage(env,chatId,"📅 أرسل الموعد YYYY-MM-DD أو أرسل - إذا كانت بلا موعد.");
   return true;
  }
  if(session.step==="due"){
   const due=text==="-"?"":normalizeDigits(text);
   if(due&&!validTaskDue(due)){await sendMessage(env,chatId,"التاريخ غير صحيح. استخدم YYYY-MM-DD أو YYYY-MM-DD HH:MM أو -.");return true;}
   await env.DB.prepare("UPDATE hs_legacy_task_sessions SET draft_due=?,step='priority',expires_at=datetime('now','+30 minutes') WHERE user_id=?").bind(due,userId).run();
   await sendMessage(env,chatId,"⭐ أرسل الأهمية من 0 إلى 5.");
   return true;
  }
  if(session.step==="priority"){
   const normalized=normalizeDigits(text),priority=Number(normalized);
   if(!/^[0-5]$/.test(normalized)){await sendMessage(env,chatId,"أرسل رقمًا من 0 إلى 5.");return true;}
   const result=await env.DB.prepare("INSERT INTO hs_legacy_tasks(user_id,title,due_text,priority,is_done,created_at) VALUES(?,?,?,?,0,datetime('now'))").bind(userId,session.draft_title,session.draft_due,priority).run();
   const id=Number(result.meta.last_row_id||0);
   if(id&&session.draft_due)await syncTaskCalendar(env,userId,id,session.draft_title,session.draft_due);
   await env.DB.prepare("DELETE FROM hs_legacy_task_sessions WHERE user_id=?").bind(userId).run();
   await listLegacyTasks(env,chatId,userId,"all","", "✅ أُضيفت المهمة الجديدة #"+id+".");
   return true;
  }
 }
 if(session.action==="edit"){
  if(session.step==="title"){
   if(!text||text.length>160){await sendMessage(env,chatId,"العنوان مطلوب وبحد أقصى 160 حرفًا. أعد إرساله أو استخدم /cancel.");return true;}
   await env.DB.prepare("UPDATE hs_legacy_task_sessions SET draft_title=?,step='due',expires_at=datetime('now','+30 minutes') WHERE user_id=?").bind(text,userId).run();
   await sendMessage(env,chatId,"📅 أرسل الموعد الجديد بصيغة YYYY-MM-DD أو أرسل - لإزالة الموعد.");
   return true;
  }
  if(session.step==="due"){
   const due=text==="-"?"":normalizeDigits(text);
   if(due&&!validTaskDue(due)){await sendMessage(env,chatId,"التاريخ غير صحيح. استخدم YYYY-MM-DD أو YYYY-MM-DD HH:MM أو -.");return true;}
   await env.DB.prepare("UPDATE hs_legacy_task_sessions SET draft_due=?,step='priority',expires_at=datetime('now','+30 minutes') WHERE user_id=?").bind(due,userId).run();
   await sendMessage(env,chatId,"⭐ أرسل الأهمية من 0 إلى 5. استخدم 0 إذا لم ترد تحديد أهمية.");
   return true;
  }
  if(session.step==="priority"){
   const normalized=normalizeDigits(text),priority=Number(normalized);
   if(!/^[0-5]$/.test(normalized)){await sendMessage(env,chatId,"أرسل رقمًا من 0 إلى 5.");return true;}
   const result=await env.DB.prepare("UPDATE hs_legacy_tasks SET title=?,due_text=?,priority=? WHERE id=? AND user_id=?").bind(session.draft_title,session.draft_due,priority,id,userId).run();
   if(result.meta.changes){
    await syncTaskCalendar(env,userId,id,session.draft_title,session.draft_due);
    await env.DB.prepare("DELETE FROM hs_legacy_task_reminder_queue WHERE task_id=? AND user_id=?").bind(id,userId).run();
   }
   await env.DB.prepare("DELETE FROM hs_legacy_task_sessions WHERE user_id=?").bind(userId).run();
   await listLegacyTasks(env,chatId,userId,"all","",result.meta.changes?"✅ تم تحديث المهمة #"+id+".":"لم أعثر على المهمة ضمن مهامك.");
   return true;
  }
 }
 if(session.action==="postpone"&&session.step==="due"){
  let due=normalizeDigits(text);
  if(/^\d{1,4}$/.test(due)){
   const days=Number(due);
   if(days<1||days>3650){await sendMessage(env,chatId,"أرسل عدد أيام من 1 إلى 3650 أو تاريخًا بصيغة YYYY-MM-DD.");return true;}
   const row=await env.DB.prepare("SELECT title,due_text FROM hs_legacy_tasks WHERE id=? AND user_id=?").bind(id,userId).first();
   if(!row){await env.DB.prepare("DELETE FROM hs_legacy_task_sessions WHERE user_id=?").bind(userId).run();await sendMessage(env,chatId,"لم أعثر على المهمة.");return true;}
   const base=new Date((row.due_text?row.due_text.slice(0,10):baghdadDateText())+"T12:00:00Z");
   base.setUTCDate(base.getUTCDate()+days);
   due=base.toISOString().slice(0,10)+(row.due_text.length>10?" "+row.due_text.slice(11,16):"");
  }
  if(!validTaskDue(due)){await sendMessage(env,chatId,"التاريخ غير صحيح. أرسل YYYY-MM-DD أو YYYY-MM-DD HH:MM أو عدد أيام من 1 إلى 3650.");return true;}
  const row=await env.DB.prepare("SELECT title FROM hs_legacy_tasks WHERE id=? AND user_id=?").bind(id,userId).first();
  const result=await env.DB.prepare("UPDATE hs_legacy_tasks SET due_text=? WHERE id=? AND user_id=?").bind(due,id,userId).run();
  if(result.meta.changes){
   await syncTaskCalendar(env,userId,id,row?.title||"",due);
   await env.DB.prepare("DELETE FROM hs_legacy_task_reminder_queue WHERE task_id=? AND user_id=?").bind(id,userId).run();
  }
  await env.DB.prepare("DELETE FROM hs_legacy_task_sessions WHERE user_id=?").bind(userId).run();
  await listLegacyTasks(env,chatId,userId,"all","",result.meta.changes?"⏭️ تم تأجيل المهمة #"+id+" إلى "+due+".":"لم أعثر على المهمة ضمن مهامك.");
  return true;
 }
 await env.DB.prepare("DELETE FROM hs_legacy_task_sessions WHERE user_id=?").bind(userId).run();
 return false;
}

async function taskStats(env,chatId,userId){
 const r=await env.DB.prepare("SELECT COUNT(*) total,SUM(CASE WHEN is_done=0 THEN 1 ELSE 0 END) open,SUM(CASE WHEN is_done=1 THEN 1 ELSE 0 END) done,SUM(CASE WHEN is_done=0 AND due_text<>'' AND substr(due_text,1,10)<? THEN 1 ELSE 0 END) overdue,SUM(CASE WHEN priority=0 THEN 1 ELSE 0 END) no_priority FROM hs_legacy_tasks WHERE user_id=?").bind(baghdadDateText(),String(userId)).first();
 await sendMessage(env,chatId,"📊 إحصائيات المهام\n\nالإجمالي: "+(r.total||0)+"\n⏳ غير مكتملة: "+(r.open||0)+"\n✅ مكتملة: "+(r.done||0)+"\n🔴 متأخرة: "+(r.overdue||0)+"\n⚪ بلا أهمية: "+(r.no_priority||0));
}
async function syncTaskCalendar(env,userId,taskId,title,due){
 await env.DB.prepare("DELETE FROM hs_legacy_calendar WHERE task_id=? AND user_id=?").bind(taskId,String(userId)).run();
 if(due)await env.DB.prepare("INSERT INTO hs_legacy_calendar (user_id,task_id,title,event_date,created_at) VALUES (?,?,?,?,datetime('now'))").bind(String(userId),taskId,title,due).run();
}
async function listLegacyProfile(env, chatId, userId) {
  const row = await env.DB.prepare(
    "SELECT full_name, university, department, stage, updated_at FROM hs_legacy_profiles WHERE user_id = ?",
  ).bind(String(userId)).first();
  if (!row) {
    await sendMessage(env, chatId, "لا يوجد ملف شخصي قديم لهذا الحساب.");
    return;
  }
  await sendMessage(env, chatId,
    "👤 ملفك الشخصي\n\n" +
    "الاسم: " + (row.full_name || "غير محدد") + "\n" +
    "الجامعة: " + (row.university || "غير محددة") + "\n" +
    "القسم: " + (row.department || "غير محدد") + "\n" +
    "المرحلة: " + (row.stage || "غير محددة") + "\n" +
    "آخر تحديث: " + (row.updated_at || "غير معروف") +
    "\n\nيمكنك تحديثه باستخدام /setprofile.");
}

async function listLegacyNotes(env, chatId, userId) {
  const result = await env.DB.prepare(
    "SELECT id, title, body, created_at FROM hs_legacy_notes WHERE user_id = ? ORDER BY id DESC LIMIT 10",
  ).bind(String(userId)).all();
  if (!result.results.length) {
    await sendMessage(env, chatId, "لا توجد ملاحظات قديمة لهذا الحساب.");
    return;
  }
  const lines = ["🗒 ملاحظاتك:"];
  for (const row of result.results) {
    lines.push("\n#" + row.id + " " + (row.title || "ملاحظة") +
      "\n" + String(row.body || "").slice(0, 2500) +
      (row.created_at ? "\n" + row.created_at : ""));
  }
  lines.push("\nلإضافة ملاحظة استخدم /note، وللحذف /delnote.");
  await sendMessage(env, chatId, lines.join("\n"));
}

async function listLegacyCalendar(env, chatId, userId) {
  const result = await env.DB.prepare(
    "SELECT id, title, event_date FROM hs_legacy_calendar WHERE user_id = ? ORDER BY event_date, id LIMIT 25",
  ).bind(String(userId)).all();
  if (!result.results.length) {
    await sendMessage(env, chatId, "لا توجد أحداث قديمة في التقويم لهذا الحساب.");
    return;
  }
  const lines = ["📅 تقويمك:"];
  for (const row of result.results) {
    lines.push("• #" + row.id + " " + row.title + " | " + row.event_date);
  }
  lines.push("لإضافة حدث استخدم /event، وللحذف /delevent.");
  await sendMessage(env, chatId, lines.join("\n"));
}

async function legacySetting(db,key,fallback){
 const row=await db.prepare("SELECT setting_value FROM hs_legacy_settings WHERE setting_key=?").bind(key).first();
 return row?.setting_value??fallback;
}
async function homeKeyboard(env){
 const rows=[];
 if(await legacyFeatureEnabled(env.DB,"feature_tasks"))rows.push([{text:await legacySetting(env.DB,"label_tasks","📝 قائمة المهام"),callback_data:"legacy_home_tasks"}]);
 if(await legacyFeatureEnabled(env.DB,"feature_calculator"))rows.push([{text:await legacySetting(env.DB,"label_calculator","🧮 الحاسبة"),web_app:{url:"https://aaa062066-dotcom.github.io/Hard-Study-/"}}]);
 if(await legacyFeatureEnabled(env.DB,"feature_pdf"))rows.push([{text:await legacySetting(env.DB,"label_pdf","📄 أدوات PDF"),callback_data:"legacy_pdf_menu"}]);
 rows.push([{text:"❔ المساعدة",callback_data:"legacy_help"}]);
 return {inline_keyboard:rows};
}
async function sendHelp(env,chatId){
 await sendMessage(env,chatId,"🛠 أوامر Hard Study\n\n/add عنوان المهمة / التاريخ / الأهمية\n/tasks عرض المهام مع أزرار التعديل والتأجيل\n/filter overdue تصفية المهام\n/search كلمة البحث\n/stats إحصائيات المهام\n/edit ID | العنوان | التاريخ أو - | الأهمية 0-5\n/postpone ID | YYYY-MM-DD أو عدد الأيام\n/cancel إلغاء التعديل أو التأجيل الجاري\n/reminders ID عرض تذكيرات المهمة\n/remind ID | المدة | صامت إضافة تذكير\n/profile عرض الملف الشخصي\n/setprofile الاسم | الجامعة | القسم | المرحلة\n/notes عرض الملاحظات\n/note العنوان | النص\n/delnote ID حذف ملاحظة\n/calendar عرض التقويم\n/event العنوان | YYYY-MM-DD إضافة حدث\n/delevent ID حذف حدث\n/admin لوحة الإدارة\n/pdf أدوات PDF وWord\n/docxpdf تحويل Word إلى PDF\n/font Arial 12 تغيير خط وحجم مستند النص\n/finishpdf إنهاء دمج PDF أو تحويل الصور إلى PDF\n/cancelpdf إلغاء جلسة الملفات\n/done ID إكمال مهمة\n/delete ID حذف مهمة\n\nالتذكيرات افتراضيًا بتوقيت بغداد، والموعد دون ساعة يُحسب 09:00 صباحًا. يمكن للمالك تغيير timezone و default_reminder_hour من /setting.");
}
function uaseStagingBase(env){
 const raw=String(env.UASE_UPLOAD_API_URL||"").trim();
 if(!raw)return null;
 const url=new URL(raw);
 if(url.protocol!=="https:")throw new Error("UASE staging URL must use HTTPS.");
 if(url.hostname==="aaa062066-dotcom-production.up.railway.app")throw new Error("The production UASE endpoint is blocked in this preview branch.");
 return url.toString().replace(/\/+$/,"");
}
function uaseUploadKeyboard(count){
 const rows=[];
 if(Number(count)>0)rows.push([{text:"✅ إنهاء الإضافة",callback_data:"uase_upload_finish"}]);
 rows.push([{text:"إلغاء الجلسة",callback_data:"uase_upload_cancel"}]);
 return {inline_keyboard:rows};
}
async function startUaseUpload(env,chatId,userId,token){
 try{if(!uaseStagingBase(env)){await sendMessage(env,chatId,"رفع UASE معطّل في المعاينة حتى يتم إعداد عنوان خادم اختبار منفصل. لم يتم إنشاء جلسة أو إرسال بيانات إلى الخادم الحي.");return;}}catch(error){await sendMessage(env,chatId,String(error.message||error));return;}
 if(!/^[A-Za-z0-9_-]{20,100}$/.test(token)){await sendMessage(env,chatId,"رابط جلسة الرفع غير صالح. ارجع إلى منصة UASE واضغط «إضافة من تيليجرام» مجددًا.");return;}
 await env.DB.prepare("DELETE FROM hs_legacy_pdf_sessions WHERE user_id=?").bind(String(userId)).run();
 await env.DB.prepare("INSERT INTO hs_legacy_upload_sessions(user_id,token,file_count,created_at,expires_at) VALUES(?,?,0,datetime('now'),datetime('now','+10 minutes')) ON CONFLICT(user_id) DO UPDATE SET token=excluded.token,file_count=0,created_at=datetime('now'),expires_at=datetime('now','+10 minutes')").bind(String(userId),token).run();
 await sendMessage(env,chatId,"📎 بدأت جلسة إضافة الملفات إلى منصة UASE.\n\nأرسل المستندات أو الصور أو الفيديوهات واحدًا تلو الآخر. بعد الانتهاء اضغط «إنهاء الإضافة».\nصلاحية الجلسة 10 دقائق.",uaseUploadKeyboard(0));
}
async function finishUaseUpload(env,chatId,userId){
 const session=await env.DB.prepare("SELECT token,file_count,expires_at,(expires_at<=datetime('now')) expired FROM hs_legacy_upload_sessions WHERE user_id=?").bind(String(userId)).first();
 if(!session){await sendMessage(env,chatId,"لا توجد جلسة رفع نشطة.");return;}
 let stagingBase;try{stagingBase=uaseStagingBase(env);}catch(error){await sendMessage(env,chatId,String(error.message||error));return;}
 if(!stagingBase){await sendMessage(env,chatId,"رفع UASE معطّل في المعاينة حتى يتم إعداد خادم اختبار منفصل.");return;}
 if(!env.UASE_BRIDGE_SECRET){await sendMessage(env,chatId,"إعداد UASE_BRIDGE_SECRET غير موجود في أسرار Worker. بقيت الجلسة محفوظة.");return;}
 if(Number(session.expired)){await env.DB.prepare("DELETE FROM hs_legacy_upload_sessions WHERE user_id=?").bind(String(userId)).run();await sendMessage(env,chatId,"انتهت صلاحية جلسة الرفع. ابدأ جلسة جديدة من منصة UASE.");return;}
 const form=new URLSearchParams({token:session.token,admin_id:String(userId)});
 const response=await fetch(stagingBase+"/api/telegram-upload/finish",{method:"POST",headers:{"X-UASE-Bridge-Secret":env.UASE_BRIDGE_SECRET,"content-type":"application/x-www-form-urlencoded"},body:form});
 let result={};try{result=await response.json();}catch{}
 if(!response.ok)throw new Error(String(result.detail||"تعذر إنهاء جلسة الرفع."));
 await env.DB.prepare("DELETE FROM hs_legacy_upload_sessions WHERE user_id=?").bind(String(userId)).run();
 await sendMessage(env,chatId,"🎉 انتهت جلسة الإضافة بنجاح.\n\n✅ إجمالي الملفات المضافة: "+Number(session.file_count||0)+"\nارجع إلى منصة UASE وحدّث قائمة الملفات.",await homeKeyboard(env));
}
async function handleUaseUpload(env,message){
 const userId=message.from?.id,chatId=message.chat?.id;if(!userId||!chatId)return false;
 const session=await env.DB.prepare("SELECT token,file_count,expires_at,(expires_at<=datetime('now')) expired FROM hs_legacy_upload_sessions WHERE user_id=?").bind(String(userId)).first();
 if(!await legacyFeatureEnabled(env.DB,"feature_uase")){await sendMessage(env,chatId,"رفع الملفات إلى UASE متوقف مؤقتًا من الإدارة.");return true;}
 if(!session)return false;
 try{if(!uaseStagingBase(env)){await env.DB.prepare("DELETE FROM hs_legacy_upload_sessions WHERE user_id=?").bind(String(userId)).run();await sendMessage(env,chatId,"رفع UASE معطّل في المعاينة لعدم وجود خادم اختبار منفصل. لم يتم إرسال الملف إلى الخادم الحي.");return true;}}catch(error){await sendMessage(env,chatId,String(error.message||error));return true;}
 const media=message.document||message.video||message.animation||(message.photo?.length?message.photo[message.photo.length-1]:null);
 if(!media)return false;
 if(Number(session.expired)){
  await env.DB.prepare("DELETE FROM hs_legacy_upload_sessions WHERE user_id=?").bind(String(userId)).run();
  await sendMessage(env,chatId,"انتهت صلاحية جلسة الرفع. ابدأ جلسة جديدة من منصة UASE.");return true;
 }
 const filename=message.document?.file_name||message.video?.file_name||message.animation?.file_name||(message.photo?"telegram_photo.jpg":"telegram_file");
 const mime=message.document?.mime_type||message.video?.mime_type||message.animation?.mime_type||(message.photo?"image/jpeg":"application/octet-stream");
 if(Number(media.file_size||0)>20*1024*1024){await sendMessage(env,chatId,"⚠️ حجم الملف يتجاوز حد تنزيل Telegram Bot API البالغ 20 MB. لم تُلغَ الجلسة. استخدم الرفع المباشر من الهاتف في منصة UASE.");return true;}
 if(!env.UASE_BRIDGE_SECRET){await sendMessage(env,chatId,"إعداد UASE_BRIDGE_SECRET غير موجود في أسرار Worker. لم يُرفع الملف وبقيت الجلسة نشطة.");return true;}
 try{
  const info=await telegram(env,"getFile",{file_id:media.file_id});
  if(!info?.file_path)throw new Error("لم يُرجع Telegram مسار الملف.");
  const download=await fetch(TELEGRAM_API+"/file/bot"+env.TELEGRAM_BOT_TOKEN+"/"+info.file_path);
  if(!download.ok)throw new Error("تعذر تنزيل الملف من Telegram.");
  const bytes=await download.arrayBuffer();
  if(!bytes.byteLength||bytes.byteLength>20*1024*1024)throw new Error("حجم الملف بعد التنزيل غير مقبول.");
  const form=new FormData();
  form.append("token",session.token);form.append("admin_id",String(userId));
  form.append("file",new Blob([bytes],{type:mime}),filename);
  const response=await fetch(uaseStagingBase(env)+"/api/telegram-upload/complete",{method:"POST",headers:{"X-UASE-Bridge-Secret":env.UASE_BRIDGE_SECRET},body:form});
  let result={};try{result=await response.json();}catch{}
  if(!response.ok)throw new Error(String(result.detail||"رفضت منصة UASE الملف."));
  const update=await env.DB.prepare("UPDATE hs_legacy_upload_sessions SET file_count=file_count+1 WHERE user_id=? AND token=? AND expires_at>datetime('now')").bind(String(userId),session.token).run();
  if(!update.meta.changes)throw new Error("انتهت جلسة الرفع أثناء معالجة الملف.");
  const count=Number(session.file_count||0)+1;
  await sendMessage(env,chatId,"✅ تمت إضافة الملف بنجاح.\n\n📎 عدد الملفات المضافة: "+count+"\nأرسل ملفًا آخر أو اضغط إنهاء الإضافة.",uaseUploadKeyboard(count));
 }catch(error){await logLegacyError(env.DB,"uase_upload",error);await sendMessage(env,chatId,"تعذر رفع الملف: "+String(error.message||error).slice(0,500)+"\nيمكنك إعادة إرسال الملف خلال صلاحية الجلسة.",uaseUploadKeyboard(session.file_count));}
 return true;
}
function xmlEscape(value){
 return String(value).replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f]/g,"").replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;").replace(/'/g,"&apos;");
}
function crc32(bytes){
 let crc=0xffffffff;
 for(const byte of bytes){crc^=byte;for(let k=0;k<8;k++)crc=(crc>>>1)^((crc&1)?0xedb88320:0);}
 return (crc^0xffffffff)>>>0;
}
function zipStored(files){
 const encoder=new TextEncoder(),local=[],central=[];let offset=0,centralSize=0;
 for(const file of files){
  const name=encoder.encode(file.name),data=encoder.encode(file.content),crc=crc32(data);
  const header=new Uint8Array(30+name.length),hv=new DataView(header.buffer);
  hv.setUint32(0,0x04034b50,true);hv.setUint16(4,20,true);hv.setUint16(6,0,true);hv.setUint16(8,0,true);
  hv.setUint16(10,0,true);hv.setUint16(12,0x21,true);hv.setUint32(14,crc,true);
  hv.setUint32(18,data.length,true);hv.setUint32(22,data.length,true);hv.setUint16(26,name.length,true);hv.setUint16(28,0,true);header.set(name,30);
  local.push(header,data);
  const c=new Uint8Array(46+name.length),cv=new DataView(c.buffer);
  cv.setUint32(0,0x02014b50,true);cv.setUint16(4,20,true);cv.setUint16(6,20,true);cv.setUint16(8,0,true);cv.setUint16(10,0,true);
  cv.setUint16(12,0,true);cv.setUint16(14,0x21,true);cv.setUint32(16,crc,true);cv.setUint32(20,data.length,true);cv.setUint32(24,data.length,true);
  cv.setUint16(28,name.length,true);cv.setUint16(30,0,true);cv.setUint16(32,0,true);cv.setUint16(34,0,true);cv.setUint16(36,0,true);cv.setUint32(38,0,true);cv.setUint32(42,offset,true);c.set(name,46);
  central.push(c);centralSize+=c.length;offset+=header.length+data.length;
 }
 const end=new Uint8Array(22),ev=new DataView(end.buffer);
 ev.setUint32(0,0x06054b50,true);ev.setUint16(4,0,true);ev.setUint16(6,0,true);ev.setUint16(8,files.length,true);ev.setUint16(10,files.length,true);ev.setUint32(12,centralSize,true);ev.setUint32(16,offset,true);ev.setUint16(20,0,true);
 const parts=[...local,...central,end],length=parts.reduce((n,x)=>n+x.length,0),out=new Uint8Array(length);let pos=0;
 for(const part of parts){out.set(part,pos);pos+=part.length;}
 return out;
}
function createDocxFromText(rawText,options={}){
 let font=options.font||"Arial",size=Number(options.size||12);
 const allowed=["Arial","Calibri","Times New Roman","Tahoma"];
 if(!allowed.includes(font))font="Arial";
 if(!Number.isInteger(size)||size<8||size>36)size=12;
 const lines=String(rawText).replace(/\r\n?/g,"\n").split("\n").slice(0,500);
 const paragraphs=lines.map(line=>{
  const m=line.match(/^(#{1,3})\s+(.+)$/),text=m?m[2]:line,level=m?m[1].length:0;
  const isHeading=level>0||(!m&&text.trim().length>0&&text.trim().length<=60&&/[：:]$/.test(text.trim()));
  const style=level?'<w:pStyle w:val="Heading'+level+'"/>':(isHeading?'<w:pStyle w:val="Heading2"/>':"");
  return '<w:p><w:pPr>'+style+'<w:bidi/><w:jc w:val="right"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="'+font+'" w:hAnsi="'+font+'" w:cs="'+font+'"/><w:rtl/><w:lang w:val="ar-IQ" w:bidi="ar-IQ"/></w:rPr><w:t xml:space="preserve">'+xmlEscape(text)+'</w:t></w:r></w:p>';
 }).join("");
 const document='<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'+paragraphs+'<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1134" w:right="1134" w:bottom="1134" w:left="1134" w:header="708" w:footer="708" w:gutter="0"/></w:sectPr></w:body></w:document>';
 const styles='<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="'+font+'" w:hAnsi="'+font+'" w:cs="'+font+'"/><w:sz w:val="'+(size*2)+'"/><w:szCs w:val="'+(size*2)+'"/><w:lang w:val="ar-IQ" w:bidi="ar-IQ"/></w:rPr></w:rPrDefault></w:docDefaults><w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>'+[1,2,3].map(n=>'<w:style w:type="paragraph" w:styleId="Heading'+n+'"><w:name w:val="heading '+n+'"/><w:basedOn w:val="Normal"/><w:rPr><w:b/><w:sz w:val="'+((size+n*2)*2)+'"/><w:szCs w:val="'+((size+n*2)*2)+'"/></w:rPr></w:style>').join("")+'</w:styles>';
 const contentTypes='<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/><Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/></Types>';
 const rootRels='<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>';
 const docRels='<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>';
 return zipStored([{name:"[Content_Types].xml",content:contentTypes},{name:"_rels/.rels",content:rootRels},{name:"word/document.xml",content:document},{name:"word/styles.xml",content:styles},{name:"word/_rels/document.xml.rels",content:docRels}]);
}
async function extractDocxText(buffer){
 const bytes=new Uint8Array(buffer),view=new DataView(bytes.buffer,bytes.byteOffset,bytes.byteLength);
 const read32=(i)=>view.getUint32(i,true),read16=(i)=>view.getUint16(i,true);
 let eocd=-1;
 for(let i=bytes.length-22;i>=Math.max(0,bytes.length-65557);i--){if(read32(i)===0x06054b50){eocd=i;break;}}
 if(eocd<0)throw new Error("ملف DOCX لا يحتوي على فهرس ZIP صالح.");
 const entries=read16(eocd+10),centralOffset=read32(eocd+16),decoder=new TextDecoder();
 let cursor=centralOffset,target=null;
 for(let n=0;n<entries;n++){
  if(read32(cursor)!==0x02014b50)throw new Error("فهرس DOCX تالف.");
  const method=read16(cursor+10),compressedSize=read32(cursor+20),nameLen=read16(cursor+28),extraLen=read16(cursor+30),commentLen=read16(cursor+32),localOffset=read32(cursor+42);
  const name=decoder.decode(bytes.slice(cursor+46,cursor+46+nameLen));
  if(name==="word/document.xml"){target={method,compressedSize,localOffset};break;}
  cursor+=46+nameLen+extraLen+commentLen;
 }
 if(!target)throw new Error("لم أعثر على نص المستند داخل ملف Word.");
 const local=target.localOffset;
 if(read32(local)!==0x04034b50)throw new Error("رأس ملف DOCX الداخلي تالف.");
 const nameLen=read16(local+26),extraLen=read16(local+28),dataStart=local+30+nameLen+extraLen;
 const compressed=bytes.slice(dataStart,dataStart+target.compressedSize);
 let xmlBytes;
 if(target.method===0)xmlBytes=compressed;
 else if(target.method===8){
  const stream=new Blob([compressed]).stream().pipeThrough(new DecompressionStream("deflate-raw"));
  xmlBytes=new Uint8Array(await new Response(stream).arrayBuffer());
 }else throw new Error("طريقة ضغط DOCX غير مدعومة.");
 let xml=decoder.decode(xmlBytes);
 xml=xml.replace(/<w:tab[^>]*\/>/g,"\t").replace(/<w:br[^>]*\/>/g,"\n").replace(/<\/w:p>/g,"\n").replace(/<[^>]+>/g,"");
 xml=xml.replace(/&lt;/g,"<").replace(/&gt;/g,">").replace(/&quot;/g,'"').replace(/&apos;/g,"'").replace(/&amp;/g,"&");
 xml=xml.replace(/&#(\d+);/g,(_,n)=>String.fromCodePoint(Number(n))).replace(/&#x([0-9a-f]+);/gi,(_,n)=>String.fromCodePoint(parseInt(n,16)));
 return xml.replace(/\n{3,}/g,"\n\n").trim();
}
async function pdfKeyboard(env){
 const pdfToWordUrl=await legacySetting(env.DB,"ilovepdf_url","https://www.ilovepdf.com/ar/pdf_to_word");
 return {inline_keyboard:[
  [{text:"📘 Word إلى PDF",callback_data:"legacy_pdf_docx"},{text:"📝 نص إلى Word",callback_data:"legacy_pdf_text_docx"}],
  [{text:"📄 نص إلى PDF",callback_data:"legacy_pdf_text_pdf"}],
  [{text:"📕 PDF إلى Word (الموقع)",url:pdfToWordUrl},{text:"📄 Word إلى نص",callback_data:"legacy_pdf_docx_text"}],
  [{text:"🗜️ ضغط PDF",callback_data:"legacy_pdf_op_compress"},{text:"🔍 OCR للـ PDF",callback_data:"legacy_pdf_op_ocr"}],
  [{text:"🖼️ PDF إلى صور",callback_data:"legacy_pdf_op_images"},{text:"📄 PDF إلى نص",callback_data:"legacy_pdf_op_text"}],
  [{text:"🖼️ صور متعددة إلى PDF",callback_data:"legacy_pdf_op_imagespdf"},{text:"📚 دمج ملفات PDF",callback_data:"legacy_pdf_op_merge"}],
  [{text:"✂️ تقسيم PDF",callback_data:"legacy_pdf_op_split"},{text:"🛠️ إصلاح PDF",callback_data:"legacy_pdf_op_repair"}],
  [{text:"📚 تحويل إلى PDF/A",callback_data:"legacy_pdf_op_pdfa"},{text:"🔢 أرقام الصفحات",callback_data:"legacy_pdf_op_pagenum"}],
  [{text:"🔄 تدوير PDF",callback_data:"legacy_pdf_op_rotate"},{text:"💧 علامة مائية",callback_data:"legacy_pdf_op_watermark"}],
  [{text:"🗑️ حذف صفحات",callback_data:"legacy_pdf_op_remove"},{text:"🔀 ترتيب الصفحات",callback_data:"legacy_pdf_op_reorder"}],
  [{text:"📌 رأس الصفحة",callback_data:"legacy_pdf_op_header"},{text:"📎 تذييل الصفحة",callback_data:"legacy_pdf_op_footer"}],
  [{text:"📝 PDF إلى Markdown",callback_data:"legacy_pdf_op_markdown"}],
  [{text:"⬅️ الرئيسية",callback_data:"legacy_home"}]
 ]};
}
async function legacyPdfLimitBytes(env){
 const value=Number(await legacySetting(env.DB,"max_pdf_mb","19"));
 const megabytes=Number.isInteger(value)&&value>=1&&value<=19?value:19;
 return megabytes*1024*1024;
}
function parseWatermarkInput(raw){
 const parts=String(raw||"").split("|").map(x=>x.trim()),text=parts[0]||"";
 if(!text||text.length>100||parts.length>10)return null;
 const out={text,transparency:35,pages:"all",vertical_position:"middle",horizontal_position:"center",font_family:"Arial Unicode MS",font_size:28,font_color:"#888888",rotation:0,layer:"below"};
 if(parts.length>1&&parts[1])out.pages=parts[1].replace(/[،؛\s]+/g,",");
 if(parts.length>2&&parts[2])out.transparency=Number(normalizeDigits(parts[2]));
 const vertical={"أعلى":"top","وسط":"middle","أسفل":"bottom",top:"top",middle:"middle",bottom:"bottom"};
 const horizontal={"يسار":"left","وسط":"center","يمين":"right",left:"left",center:"center",right:"right"};
 if(parts.length>3&&parts[3])out.vertical_position=vertical[parts[3]];
 if(parts.length>4&&parts[4])out.horizontal_position=horizontal[parts[4]];
 if(parts.length>5&&parts[5])out.font_family=parts[5];
 if(parts.length>6&&parts[6])out.font_size=Number(normalizeDigits(parts[6]));
 if(parts.length>7&&parts[7])out.font_color=parts[7];
 if(parts.length>8&&parts[8])out.rotation=Number(normalizeDigits(parts[8]));
 if(parts.length>9&&parts[9])out.layer=({"فوق":"above","تحت":"below",above:"above",below:"below"})[parts[9]];
 const pages=/^(all|\d+(?:-\d+)?(?:,\d+(?:-\d+)?)*|-?\d+-end)$/i;
 const fonts=["Arial Unicode MS","Arial","Courier","Helvetica","Times New Roman","Verdana"];
 if(!pages.test(out.pages)||!Number.isInteger(out.transparency)||out.transparency<1||out.transparency>100||
  !["top","middle","bottom"].includes(out.vertical_position)||!["left","center","right"].includes(out.horizontal_position)||
  !fonts.includes(out.font_family)||!Number.isInteger(out.font_size)||out.font_size<6||out.font_size>72||
  !/^#[0-9a-f]{6}$/i.test(out.font_color)||!Number.isInteger(out.rotation)||out.rotation<0||out.rotation>360||
  !["above","below"].includes(out.layer))return null;
 return out;
}
function pdfOperationDetails(operation){
 const map={
  compress:{tool:"compress",label:"ضغط PDF",extension:"pdf",mime:"application/pdf",options:{compression_level:"recommended"}},
  ocr:{tool:"pdfocr",label:"OCR وتحويل PDF ممسوح إلى قابل للبحث",extension:"pdf",mime:"application/pdf",options:{}},
  images:{tool:"pdfjpg",label:"تحويل صفحات PDF إلى صور JPG",extension:"zip",mime:"application/zip",options:{pdfjpg_mode:"pages"}},
  text:{tool:"extract",label:"استخراج النص من PDF",extension:"txt",mime:"text/plain",options:{}},
  split:{tool:"split",label:"تقسيم PDF حسب نطاقات الصفحات",extension:"zip",mime:"application/zip",options:{split_mode:"ranges"}},
  repair:{tool:"repair",label:"إصلاح ملف PDF",extension:"pdf",mime:"application/pdf",options:{}},
  pdfa:{tool:"pdfa",label:"تحويل PDF إلى PDF/A",extension:"pdf",mime:"application/pdf",options:{}},
  pagenum:{tool:"pagenumber",label:"إضافة أرقام الصفحات",extension:"pdf",mime:"application/pdf",options:{}},
  markdown:{tool:"pdfmarkdown",label:"تحويل PDF إلى Markdown",extension:"md",mime:"text/markdown",options:{}},
  merge:{tool:"merge",label:"دمج ملفات PDF",extension:"pdf",mime:"application/pdf",options:{},batch:true},
  imagespdf:{tool:"imagepdf",label:"دمج الصور في ملف PDF واحد",extension:"pdf",mime:"application/pdf",options:{merge_after:true},batch:true},
  rotate:{tool:"rotate",label:"تدوير PDF",extension:"pdf",mime:"application/pdf",options:{}},
  watermark:{tool:"watermark",label:"إضافة علامة مائية",extension:"pdf",mime:"application/pdf",options:{transparency:35,layer:"below"}},
  header:{tool:"watermark",label:"إضافة رأس الصفحة",extension:"pdf",mime:"application/pdf",options:{transparency:100,layer:"above",vertical_position:"top",horizontal_position:"left",font_size:10,font_color:"#333333"}},
  footer:{tool:"watermark",label:"إضافة تذييل الصفحة",extension:"pdf",mime:"application/pdf",options:{transparency:100,layer:"above",vertical_position:"bottom",horizontal_position:"left",font_size:10,font_color:"#333333"}},
  remove:{tool:"split",label:"حذف صفحات محددة",extension:"pdf",mime:"application/pdf",options:{split_mode:"remove_pages"}},
  reorder:{tool:"split",label:"إعادة ترتيب صفحات PDF",extension:"pdf",mime:"application/pdf",options:{split_mode:"ranges",merge_after:true}}
 };
 return map[operation]||null;
}
async function startPdfOperation(env,chatId,userId,operation){
 const details=pdfOperationDetails(operation);if(!details){await sendMessage(env,chatId,"هذه الأداة غير متاحة حاليًا.");return;}
 await env.DB.prepare("DELETE FROM hs_legacy_upload_sessions WHERE user_id=?").bind(String(userId)).run();
 await env.DB.prepare("DELETE FROM hs_legacy_pdf_batch_files WHERE user_id=?").bind(String(userId)).run();
 let sessionOperation="pdf_"+operation,initialOptions={};
 if(operation==="watermark")sessionOperation="pdf_watermark_text";
 if(operation==="header")sessionOperation="pdf_header_text";
 if(operation==="footer")sessionOperation="pdf_footer_text";
 if(operation==="remove")sessionOperation="pdf_remove_pages";
 if(operation==="reorder")sessionOperation="pdf_reorder_pages";
 if(operation==="split")sessionOperation="pdf_split_ranges";
 await env.DB.prepare("INSERT INTO hs_legacy_pdf_sessions(user_id,operation,created_at,expires_at,files_json) VALUES(?,?,datetime('now'),datetime('now','+10 minutes'),?) ON CONFLICT(user_id) DO UPDATE SET operation=excluded.operation,created_at=datetime('now'),expires_at=datetime('now','+10 minutes'),files_json=excluded.files_json").bind(String(userId),sessionOperation,JSON.stringify(initialOptions)).run();
 if(operation==="rotate"){
  await sendMessage(env,chatId,"🔄 اختر زاوية تدوير ملف PDF:",{inline_keyboard:[[{text:"90°",callback_data:"legacy_pdf_rotate_90"},{text:"180°",callback_data:"legacy_pdf_rotate_180"},{text:"270°",callback_data:"legacy_pdf_rotate_270"}],[{text:"إلغاء",callback_data:"legacy_pdf_cancel"}]]});
  return;
 }
 if(operation==="watermark"){await sendMessage(env,chatId,"💧 أرسل نص العلامة المائية وإعداداتها الاختيارية.");return;}
 if(operation==="header"){await sendMessage(env,chatId,"📌 أرسل نص رأس الصفحة. يمكن تخصيص الخط واللون والصفحات بنفس صيغة العلامة المائية.");return;}
 if(operation==="footer"){await sendMessage(env,chatId,"📎 أرسل نص تذييل الصفحة. يمكن تخصيص الخط واللون والصفحات بنفس صيغة العلامة المائية.");return;}
 if(operation==="remove"){await sendMessage(env,chatId,"🗑️ أرسل أرقام الصفحات المراد حذفها، مثل: 2-4,6,8-9");return;}
 if(operation==="reorder"){await sendMessage(env,chatId,"🔀 أرسل ترتيب الصفحات الجديد، مثل: 3,1,2,5-6. اكتب كل الصفحات بالترتيب المطلوب.");return;}
 if(operation==="split"){await sendMessage(env,chatId,"✂️ أرسل نطاقات التقسيم، مثل: 1-3,4-6,7-9. سينشأ ملف PDF مستقل لكل نطاق داخل ZIP.");return;}
 await sendMessage(env,chatId,details.batch?("📄 "+details.label+"\n\n"+(operation==="merge"?"أرسل ملفي PDF أو أكثر بالترتيب المطلوب.":"أرسل صورة واحدة أو أكثر (أو ملفات صور) بالترتيب المطلوب.")+"\nبعد الانتهاء أرسل /finishpdf. الجلسة صالحة 10 دقائق.") : ("📄 "+details.label+"\n\nأرسل ملف PDF خلال 10 دقائق لتنفيذ العملية."),{inline_keyboard:[[{text:"إلغاء",callback_data:"legacy_pdf_cancel"}]]});
}

async function runILoveApiFile(env,tool,fileName,bytes,options={}){
 const headers={"X-Api-Key":env.ILOVEAPI_SECRET_KEY};
 const start=await fetch("https://api.ilovepdf.com/v1/start/"+tool,{headers});
 if(!start.ok)throw new Error("تعذر بدء مهمة iLoveAPI ("+tool+").");
 const task=await start.json();if(!task.server||!task.task)throw new Error("لم تُرجع iLoveAPI بيانات المهمة.");
 const uploadForm=new FormData();uploadForm.append("task",task.task);uploadForm.append("file",new Blob([bytes],{type:"application/pdf"}),fileName);
 const upload=await fetch("https://"+task.server+"/v1/upload",{method:"POST",headers,body:uploadForm});
 if(!upload.ok)throw new Error("رفضت iLoveAPI استلام ملف PDF.");
 const uploaded=await upload.json();if(!uploaded.server_filename)throw new Error("لم يؤكد iLoveAPI استلام الملف.");
 const process=await fetch("https://"+task.server+"/v1/process",{method:"POST",headers:{...headers,"content-type":"application/json"},body:JSON.stringify({task:task.task,tool,files:[{server_filename:uploaded.server_filename,filename:fileName}],...options})});
 if(!process.ok)throw new Error("فشلت عملية "+tool+" لدى iLoveAPI.");
 const result=await process.json();if(!["TaskSuccess","TaskSuccessWithWarnings"].includes(result.status))throw new Error(result.status_message||"فشلت معالجة الملف.");
 const output=await fetch("https://"+task.server+"/v1/download/"+task.task,{headers});
 if(!output.ok)throw new Error("تعذر تنزيل الملف الناتج من iLoveAPI.");
 const outputBytes=await output.arrayBuffer();if(!outputBytes.byteLength)throw new Error("أعاد iLoveAPI ملفًا فارغًا.");
 return outputBytes;
}
async function startTextDocument(env,chatId,userId,operation){
 await env.DB.prepare("DELETE FROM hs_legacy_upload_sessions WHERE user_id=?").bind(String(userId)).run();
 await env.DB.prepare("DELETE FROM hs_legacy_pdf_batch_files WHERE user_id=?").bind(String(userId)).run();
 await env.DB.prepare("INSERT INTO hs_legacy_pdf_sessions(user_id,operation,created_at,expires_at,files_json) VALUES(?,?,datetime('now'),datetime('now','+10 minutes'),?) ON CONFLICT(user_id) DO UPDATE SET operation=excluded.operation,created_at=datetime('now'),expires_at=datetime('now','+10 minutes'),files_json=excluded.files_json").bind(String(userId),operation,JSON.stringify({font:"Arial",size:12})).run();
 await sendMessage(env,chatId,"📝 أرسل النص لتحويله إلى "+(operation==="text_pdf"?"PDF":"Word")+".\nالافتراضي: Arial، حجم 12، A4، واتجاه عربي من اليمين إلى اليسار.\nلتغيير الخط والحجم أرسل أولًا: /font Times New Roman 14\nالجلسة صالحة 10 دقائق.");
}
async function startTextDocx(env,chatId,userId){return startTextDocument(env,chatId,userId,"text_docx");}
async function startTextPdf(env,chatId,userId){return startTextDocument(env,chatId,userId,"text_pdf");}
async function startDocxText(env,chatId,userId){
 await env.DB.prepare("DELETE FROM hs_legacy_upload_sessions WHERE user_id=?").bind(String(userId)).run();
 await env.DB.prepare("DELETE FROM hs_legacy_pdf_batch_files WHERE user_id=?").bind(String(userId)).run();
 await env.DB.prepare("INSERT INTO hs_legacy_pdf_sessions(user_id,operation,created_at,expires_at,files_json) VALUES(?,'docx_text',datetime('now'),datetime('now','+10 minutes'),'{}') ON CONFLICT(user_id) DO UPDATE SET operation='docx_text',created_at=datetime('now'),expires_at=datetime('now','+10 minutes'),files_json='{}'").bind(String(userId)).run();
 await sendMessage(env,chatId,"📄 أرسل ملف Word بصيغة DOCX لاستخراج النص منه. الجلسة صالحة 10 دقائق.");
}
async function startDocxPdf(env,chatId,userId){
 await env.DB.prepare("DELETE FROM hs_legacy_upload_sessions WHERE user_id=?").bind(String(userId)).run();
 await env.DB.prepare("DELETE FROM hs_legacy_pdf_batch_files WHERE user_id=?").bind(String(userId)).run();
 await env.DB.prepare("INSERT INTO hs_legacy_pdf_sessions(user_id,operation,created_at,expires_at) VALUES(?,'docx_pdf',datetime('now'),datetime('now','+10 minutes')) ON CONFLICT(user_id) DO UPDATE SET operation='docx_pdf',created_at=datetime('now'),expires_at=datetime('now','+10 minutes'),files_json='[]'").bind(String(userId)).run();
 await sendMessage(env,chatId,"📘 أرسل ملف Word بصيغة DOCX خلال 10 دقائق لتحويله إلى PDF.\nتعتمد جودة التحويل على خدمة iLoveAPI.",{inline_keyboard:[[{text:"إلغاء",callback_data:"legacy_pdf_cancel"}]]});
}
async function runILoveApiFiles(env,tool,files,options={}){
 const headers={"X-Api-Key":env.ILOVEAPI_SECRET_KEY};
 const start=await fetch("https://api.ilovepdf.com/v1/start/"+tool,{headers});
 if(!start.ok)throw new Error("تعذر بدء مهمة iLoveAPI ("+tool+").");
 const task=await start.json();if(!task.server||!task.task)throw new Error("لم تُرجع iLoveAPI بيانات المهمة.");
 const serverFiles=[];
 for(const file of files){
  const form=new FormData();form.append("task",task.task);form.append("file",new Blob([file.bytes],{type:file.mime}),file.name);
  const upload=await fetch("https://"+task.server+"/v1/upload",{method:"POST",headers,body:form});
  if(!upload.ok)throw new Error("تعذر رفع أحد الملفات إلى iLoveAPI.");
  const result=await upload.json();if(!result.server_filename)throw new Error("لم يؤكد iLoveAPI استلام أحد الملفات.");
  serverFiles.push({server_filename:result.server_filename,filename:file.name,...(Number.isInteger(file.rotate)?{rotate:file.rotate}:{})});
 }
 const process=await fetch("https://"+task.server+"/v1/process",{method:"POST",headers:{...headers,"content-type":"application/json"},body:JSON.stringify({task:task.task,tool,files:serverFiles,...options})});
 if(!process.ok)throw new Error("فشلت عملية "+tool+" لدى iLoveAPI.");
 const result=await process.json();if(!["TaskSuccess","TaskSuccessWithWarnings"].includes(result.status))throw new Error(result.status_message||"فشلت معالجة الملفات.");
 const output=await fetch("https://"+task.server+"/v1/download/"+task.task,{headers});
 if(!output.ok)throw new Error("تعذر تنزيل الملف الناتج من iLoveAPI.");
 const bytes=await output.arrayBuffer();if(!bytes.byteLength)throw new Error("أعاد iLoveAPI ملفًا فارغًا.");
 return bytes;
}
async function handlePdfUpload(env,message){
 if(!message.from?.id)return false;
 const uid=String(message.from.id),chatId=message.chat.id;
 const session=await env.DB.prepare("SELECT operation,(expires_at<=datetime('now')) expired FROM hs_legacy_pdf_sessions WHERE user_id=?").bind(uid).first();
 if(session&&!await legacyFeatureEnabled(env.DB,"feature_pdf")){await env.DB.prepare("DELETE FROM hs_legacy_pdf_sessions WHERE user_id=?").bind(uid).run();await env.DB.prepare("DELETE FROM hs_legacy_pdf_batch_files WHERE user_id=?").bind(uid).run();await sendMessage(env,chatId,"أدوات PDF متوقفة مؤقتًا من الإدارة.");return true;}
 if(!session)return false;
 const maxPdfBytes=await legacyPdfLimitBytes(env);
 if(Number(session.expired)){await env.DB.prepare("DELETE FROM hs_legacy_pdf_sessions WHERE user_id=?").bind(uid).run();await env.DB.prepare("DELETE FROM hs_legacy_pdf_batch_files WHERE user_id=?").bind(uid).run();await sendMessage(env,chatId,"انتهت صلاحية جلسة التحويل. ابدأ من قائمة PDF مجددًا.");return true;}
 if(session.operation==="docx_text"){
  const file=message.document;if(!file)return false;
  if(!String(file.file_name||"").toLowerCase().endsWith(".docx")){await sendMessage(env,chatId,"أرسل ملف Word بصيغة DOCX.");return true;}
  if(Number(file.file_size||0)>maxPdfBytes){await sendMessage(env,chatId,"حجم الملف يتجاوز 20 MB.");return true;}
  try{
   const info=await telegram(env,"getFile",{file_id:file.file_id});
   const response=await fetch(TELEGRAM_API+"/file/bot"+env.TELEGRAM_BOT_TOKEN+"/"+info.file_path);
   if(!response.ok)throw new Error("تعذر تنزيل ملف Word.");
   const bytes=await response.arrayBuffer();if(!bytes.byteLength||bytes.byteLength>maxPdfBytes)throw new Error("حجم ملف Word غير مقبول.");
   const extracted=await extractDocxText(bytes);if(!extracted)throw new Error("لم أجد نصًا قابلًا للاستخراج في المستند.");
   if(extracted.length<=3500)await sendMessage(env,chatId,"📄 النص المستخرج:\n\n"+extracted);
   else{
    const form=new FormData();form.append("chat_id",String(chatId));form.append("document",new Blob([extracted],{type:"text/plain;charset=utf-8"}),"extracted_text.txt");form.append("caption","✅ تم استخراج النص من ملف Word.");
    const sent=await fetch(TELEGRAM_API+"/bot"+env.TELEGRAM_BOT_TOKEN+"/sendDocument",{method:"POST",body:form});
    const result=await sent.json();if(!sent.ok||!result.ok)throw new Error("تعذر إرسال النص المستخرج.");
   }
   await env.DB.prepare("DELETE FROM hs_legacy_pdf_sessions WHERE user_id=?").bind(uid).run();
  }catch(error){await logLegacyError(env.DB,"docx_text",error);await sendMessage(env,chatId,"تعذر استخراج النص: "+String(error.message||error).slice(0,300));}
  return true;
 }
 if(session.operation.startsWith("pdf_")){
  const operation=session.operation.slice(4),details=pdfOperationDetails(operation);
  if(!details)return false;
  if(details.batch){
   let fileId="",fileName="",mime="",size=0;
   if(operation==="merge"){
    const doc=message.document;if(!doc)return false;
    if(!String(doc.file_name||"").toLowerCase().endsWith(".pdf")){await sendMessage(env,chatId,"أرسل ملفات PDF فقط لعملية الدمج.");return true;}
    fileId=doc.file_id;fileName=doc.file_name;mime="application/pdf";size=Number(doc.file_size||0);
   }else{
    if(message.photo?.length){const photo=message.photo[message.photo.length-1];fileId=photo.file_id;fileName="image_"+Number(message.message_id||0)+".jpg";mime="image/jpeg";size=Number(photo.file_size||0);}
    else if(message.document){
     const doc=message.document;fileId=doc.file_id;fileName=doc.file_name||"image";
     mime=doc.mime_type||"application/octet-stream";
     if(!/^image\/(jpeg|png|tiff)$/.test(mime)&&! /\.(jpe?g|png|tiff?)$/i.test(fileName)){await sendMessage(env,chatId,"أرسل صور JPG أو PNG أو TIFF فقط.");return true;}
     size=Number(doc.file_size||0);
    }else return false;
   }
   if(size>maxPdfBytes){await sendMessage(env,chatId,"حجم الملف يتجاوز 20 MB.");return true;}
   const count=await env.DB.prepare("SELECT COUNT(*) total FROM hs_legacy_pdf_batch_files WHERE user_id=?").bind(uid).first();
   if(Number(count?.total||0)>=10){await sendMessage(env,chatId,"وصلت إلى الحد الأقصى وهو 10 ملفات في الجلسة. أرسل /finishpdf للمتابعة.");return true;}
   await env.DB.prepare("INSERT INTO hs_legacy_pdf_batch_files(user_id,file_id,file_name,mime_type,file_size,message_id,created_at) VALUES(?,?,?,?,?,?,datetime('now'))").bind(uid,fileId,fileName,mime,size,Number(message.message_id||0)).run();
   await env.DB.prepare("UPDATE hs_legacy_pdf_sessions SET expires_at=datetime('now','+10 minutes') WHERE user_id=?").bind(uid).run();
   await sendMessage(env,chatId,"✅ تمت إضافة الملف ("+(Number(count?.total||0)+1)+"). أرسل المزيد أو اكتب /finishpdf عند الانتهاء.");
   return true;
  }
  const file=message.document;
  if(!file)return false;
  if(!String(file.file_name||"").toLowerCase().endsWith(".pdf")){await sendMessage(env,chatId,"أرسل ملف PDF لهذه الأداة.");return true;}
  if(Number(file.file_size||0)>maxPdfBytes){await sendMessage(env,chatId,"حجم الملف يتجاوز حد تنزيل Telegram البالغ 20 MB.");return true;}
  if(!env.ILOVEAPI_SECRET_KEY){await sendMessage(env,chatId,"يلزم إضافة سر ILOVEAPI_SECRET_KEY إلى إعدادات Preview Worker لتشغيل أدوات PDF.");return true;}
  try{
   await sendMessage(env,chatId,"⏳ جارٍ تنفيذ: "+details.label+"...");
   const info=await telegram(env,"getFile",{file_id:file.file_id});
   const download=await fetch(TELEGRAM_API+"/file/bot"+env.TELEGRAM_BOT_TOKEN+"/"+info.file_path);
   if(!download.ok)throw new Error("تعذر تنزيل ملف PDF من Telegram.");
   const bytes=await download.arrayBuffer();if(!bytes.byteLength||bytes.byteLength>maxPdfBytes)throw new Error("حجم الملف غير مقبول.");
   if(!new Uint8Array(bytes).slice(0,5).every((x,i)=>x===[37,80,68,70,45][i]))throw new Error("الملف المرسل ليس PDF صالحًا.");
   let sessionOptions={};try{const saved=JSON.parse(session.files_json||"{}");if(saved&&typeof saved==="object"&&!Array.isArray(saved))sessionOptions=saved;}catch{}
   const fileInput={name:file.file_name,mime:"application/pdf",bytes};
   const options={...details.options};
   if(operation==="rotate"){
    if(![90,180,270].includes(Number(sessionOptions.rotate))){await sendMessage(env,chatId,"اختر زاوية التدوير أولًا.");return true;}
    fileInput.rotate=Number(sessionOptions.rotate);
   }
   if(["watermark","header","footer"].includes(operation)){
    if(!String(sessionOptions.text||"").trim()){await sendMessage(env,chatId,"أرسل النص المطلوب أولًا.");return true;}
    Object.assign(options,sessionOptions);
   }
   if(operation==="remove"){
    if(!String(sessionOptions.remove_pages||"").trim()){await sendMessage(env,chatId,"أرسل الصفحات المطلوب حذفها أولًا.");return true;}
    options.remove_pages=sessionOptions.remove_pages;
   }
   if(operation==="split"){
    if(!String(sessionOptions.ranges||"").trim()){await sendMessage(env,chatId,"أرسل نطاقات التقسيم أولًا.");return true;}
    options.ranges=sessionOptions.ranges;
   }
   if(operation==="reorder"){
    if(!String(sessionOptions.ranges||"").trim()){await sendMessage(env,chatId,"أرسل ترتيب الصفحات أولًا.");return true;}
    options.ranges=sessionOptions.ranges;
   }
   const output=await runILoveApiFiles(env,details.tool,[fileInput],options);
   if(output.byteLength>45*1024*1024)throw new Error("حجم الملف الناتج يتجاوز حد الإرسال 45 MB.");
   const view=new Uint8Array(output),isPdf=view.length>=5&&[37,80,68,70,45].every((x,i)=>view[i]===x),isZip=view.length>=4&&view[0]===80&&view[1]===75;
   const extension=isPdf?"pdf":isZip?"zip":operation==="markdown"?"md":"txt",mime=isPdf?"application/pdf":isZip?"application/zip":operation==="markdown"?"text/markdown":"text/plain";
   const base=file.file_name.replace(/\.pdf$/i,"");
   const form=new FormData();form.append("chat_id",String(chatId));form.append("document",new Blob([output],{type:mime}),base+"_"+operation+"."+extension);form.append("caption","✅ اكتملت العملية: "+details.label);
   const sent=await fetch(TELEGRAM_API+"/bot"+env.TELEGRAM_BOT_TOKEN+"/sendDocument",{method:"POST",body:form});
   const result=await sent.json();if(!sent.ok||!result.ok)throw new Error("تعذر إرسال الملف الناتج إلى Telegram.");
   await env.DB.prepare("DELETE FROM hs_legacy_pdf_sessions WHERE user_id=?").bind(uid).run();
  }catch(error){await logLegacyError(env.DB,"pdf_"+operation,error);await sendMessage(env,chatId,"تعذر إكمال العملية: "+String(error.message||error).slice(0,350)+"\nيمكنك إعادة المحاولة من قائمة أدوات PDF.");}
  return true;
 }
 if(session.operation!=="docx_pdf")return false;
 const file=message.document;
 if(!String(file.file_name||"").toLowerCase().endsWith(".docx")){await sendMessage(env,chatId,"أرسل ملف DOCX فقط.");return true;}
 if(Number(file.file_size||0)>maxPdfBytes){await sendMessage(env,chatId,"حجم الملف يتجاوز حد تنزيل Telegram البالغ 20 MB.");return true;}
 if(!env.ILOVEAPI_SECRET_KEY){await sendMessage(env,chatId,"يلزم إضافة سر ILOVEAPI_SECRET_KEY إلى إعدادات Preview Worker قبل تشغيل تحويل Word إلى PDF.");return true;}
 try{
  await sendMessage(env,chatId,"⏳ جارٍ تحويل ملف Word إلى PDF...");
  const info=await telegram(env,"getFile",{file_id:file.file_id});
  const download=await fetch(TELEGRAM_API+"/file/bot"+env.TELEGRAM_BOT_TOKEN+"/"+info.file_path);
  if(!download.ok)throw new Error("تعذر تنزيل ملف Word من Telegram.");
  const bytes=await download.arrayBuffer();
  if(!bytes.byteLength||bytes.byteLength>maxPdfBytes)throw new Error("حجم الملف غير مقبول.");
  const headers={"X-Api-Key":env.ILOVEAPI_SECRET_KEY};
  const start=await fetch("https://api.ilovepdf.com/v1/start/officepdf",{headers});
  if(!start.ok)throw new Error("تعذر بدء مهمة iLoveAPI.");
  const task=await start.json();
  if(!task.server||!task.task)throw new Error("لم تُرجع iLoveAPI بيانات المهمة.");
  const uploadForm=new FormData();
  uploadForm.append("task",task.task);
  uploadForm.append("file",new Blob([bytes],{type:file.mime_type||"application/vnd.openxmlformats-officedocument.wordprocessingml.document"}),file.file_name);
  const upload=await fetch("https://"+task.server+"/v1/upload",{method:"POST",headers,body:uploadForm});
  if(!upload.ok)throw new Error("رفضت iLoveAPI استلام ملف Word.");
  const uploaded=await upload.json();
  if(!uploaded.server_filename)throw new Error("لم يؤكد iLoveAPI استلام الملف.");
  const process=await fetch("https://"+task.server+"/v1/process",{method:"POST",headers:{...headers,"content-type":"application/json"},body:JSON.stringify({task:task.task,tool:"officepdf",files:[{server_filename:uploaded.server_filename,filename:file.file_name}]})});
  if(!process.ok)throw new Error("فشلت عملية تحويل Word إلى PDF.");
  const result=await process.json();
  if(!["TaskSuccess","TaskSuccessWithWarnings"].includes(result.status))throw new Error(result.status_message||"فشلت عملية التحويل.");
  const output=await fetch("https://"+task.server+"/v1/download/"+task.task,{headers});
  if(!output.ok)throw new Error("تعذر تنزيل ملف PDF الناتج.");
  const pdf=await output.arrayBuffer();
  if(!new Uint8Array(pdf).slice(0,5).every((x,i)=>x===[37,80,68,70,45][i]))throw new Error("صيغة الملف الناتج ليست PDF مباشرًا؛ لم أرسل ملفًا غير متحقق.");
  const form=new FormData();
  form.append("chat_id",String(chatId));
  form.append("document",new Blob([pdf],{type:"application/pdf"}),file.file_name.replace(/\.docx$/i,"")+".pdf");
  form.append("caption","✅ تم تحويل Word إلى PDF.");
  const sent=await fetch(TELEGRAM_API+"/bot"+env.TELEGRAM_BOT_TOKEN+"/sendDocument",{method:"POST",body:form});
  const sentResult=await sent.json();
  if(!sent.ok||!sentResult.ok)throw new Error("تعذر إرسال ملف PDF إلى Telegram.");
  await env.DB.prepare("DELETE FROM hs_legacy_pdf_sessions WHERE user_id=?").bind(uid).run();
 }catch(error){await logLegacyError(env.DB,"pdf_docx",error);await sendMessage(env,chatId,"تعذر إكمال التحويل: "+String(error.message||error).slice(0,350)+"\nيمكنك إعادة إرسال الملف أو بدء محاولة جديدة باستخدام /docxpdf.");}
 return true;
}
async function finishPdfBatch(env,message){
 const parsed=commandOf(message.text||"");
 if(!parsed||!["finishpdf","cancelpdf"].includes(parsed.command))return false;
 const uid=String(message.from.id),chatId=message.chat.id;
 const session=await env.DB.prepare("SELECT operation,files_json,(expires_at<=datetime('now')) expired FROM hs_legacy_pdf_sessions WHERE user_id=?").bind(uid).first();
 if(!session)return false;
 if(!await legacyFeatureEnabled(env.DB,"feature_pdf")){await env.DB.prepare("DELETE FROM hs_legacy_pdf_sessions WHERE user_id=?").bind(uid).run();await env.DB.prepare("DELETE FROM hs_legacy_pdf_batch_files WHERE user_id=?").bind(uid).run();await sendMessage(env,chatId,"أدوات PDF متوقفة مؤقتًا من الإدارة.");return true;}
 if(parsed.command==="cancelpdf"){await env.DB.prepare("DELETE FROM hs_legacy_pdf_sessions WHERE user_id=?").bind(uid).run();await env.DB.prepare("DELETE FROM hs_legacy_pdf_batch_files WHERE user_id=?").bind(uid).run();await sendMessage(env,chatId,"تم إلغاء جلسة ملفات PDF.");return true;}
 if(!["pdf_merge","pdf_imagespdf"].includes(session.operation))return false;
 if(Number(session.expired)){await env.DB.prepare("DELETE FROM hs_legacy_pdf_sessions WHERE user_id=?").bind(uid).run();await env.DB.prepare("DELETE FROM hs_legacy_pdf_batch_files WHERE user_id=?").bind(uid).run();await sendMessage(env,chatId,"انتهت صلاحية جلسة الملفات. ابدأ من قائمة PDF مجددًا.");return true;}
 const listed=await env.DB.prepare("SELECT file_id,file_name,mime_type,file_size FROM hs_legacy_pdf_batch_files WHERE user_id=? ORDER BY message_id,id").bind(uid).all();
 const entries=listed.results||[];
 const minimum=session.operation==="pdf_merge"?2:1;
 if(entries.length<minimum){await sendMessage(env,chatId,session.operation==="pdf_merge"?"أضف ملفي PDF على الأقل قبل الدمج.":"أرسل صورة واحدة على الأقل قبل التحويل.");return true;}
 if(!env.ILOVEAPI_SECRET_KEY){await sendMessage(env,chatId,"يلزم إضافة سر ILOVEAPI_SECRET_KEY إلى Preview Worker.");return true;}
 try{
 const maxPdfBytes=await legacyPdfLimitBytes(env);
  await sendMessage(env,chatId,"⏳ جارٍ تجهيز "+entries.length+" ملفات ومعالجتها...");
  const files=[];let total=0;
  for(const entry of entries){
   const info=await telegram(env,"getFile",{file_id:entry.file_id});
   if(!info?.file_path)throw new Error("تعذر تحديد مسار أحد الملفات.");
   const response=await fetch(TELEGRAM_API+"/file/bot"+env.TELEGRAM_BOT_TOKEN+"/"+info.file_path);
   if(!response.ok)throw new Error("تعذر تنزيل أحد الملفات من Telegram.");
   const bytes=await response.arrayBuffer();if(!bytes.byteLength||bytes.byteLength>maxPdfBytes)throw new Error("أحد الملفات فارغ أو يتجاوز 20 MB.");
   total+=bytes.byteLength;if(total>40*1024*1024)throw new Error("الحجم الإجمالي للملفات يتجاوز 40 MB.");
   files.push({name:entry.file_name,mime:entry.mime_type,bytes});
  }
  const details=pdfOperationDetails(session.operation.slice(4));
  const output=await runILoveApiFiles(env,details.tool,files,details.options);
  const view=new Uint8Array(output);
  if(view.length<5||![37,80,68,70,45].every((x,i)=>view[i]===x))throw new Error("لم يُرجع iLoveAPI ملف PDF صالحًا.");
  if(output.byteLength>45*1024*1024)throw new Error("حجم PDF الناتج يتجاوز حد الإرسال 45 MB.");
  const name=session.operation==="pdf_merge"?"merged_documents.pdf":"images_to_pdf.pdf";
  const form=new FormData();form.append("chat_id",String(chatId));form.append("document",new Blob([output],{type:"application/pdf"}),name);form.append("caption","✅ اكتملت العملية وأُنشئ ملف PDF واحد.");
  const sent=await fetch(TELEGRAM_API+"/bot"+env.TELEGRAM_BOT_TOKEN+"/sendDocument",{method:"POST",body:form});
  const result=await sent.json();if(!sent.ok||!result.ok)throw new Error("تعذر إرسال ملف PDF الناتج.");
  await env.DB.prepare("DELETE FROM hs_legacy_pdf_sessions WHERE user_id=?").bind(uid).run();
  await env.DB.prepare("DELETE FROM hs_legacy_pdf_batch_files WHERE user_id=?").bind(uid).run();
 }catch(error){await logLegacyError(env.DB,session.operation,error);await sendMessage(env,chatId,"تعذر إكمال العملية: "+String(error.message||error).slice(0,350)+"\nيمكنك إعادة المحاولة بإرسال /finishpdf مجددًا.");}
 return true;
}

async function handlePdfOptionTextSession(env,message){
 const uid=String(message.from.id),chatId=message.chat.id,text=String(message.text||"").trim();
 const session=await env.DB.prepare("SELECT operation,(expires_at<=datetime('now')) expired FROM hs_legacy_pdf_sessions WHERE user_id=?").bind(uid).first();
 if(!session||!["pdf_watermark_text","pdf_header_text","pdf_footer_text","pdf_remove_pages","pdf_reorder_pages","pdf_split_ranges"].includes(session.operation))return false;
 if(Number(session.expired)){await env.DB.prepare("DELETE FROM hs_legacy_pdf_sessions WHERE user_id=?").bind(uid).run();await sendMessage(env,chatId,"انتهت جلسة إعداد PDF. ابدأ من قائمة الأدوات مجددًا.");return true;}
 if(!await legacyFeatureEnabled(env.DB,"feature_pdf")){await env.DB.prepare("DELETE FROM hs_legacy_pdf_sessions WHERE user_id=?").bind(uid).run();await sendMessage(env,chatId,"أدوات PDF متوقفة مؤقتًا من الإدارة.");return true;}
 if(text==="/cancelpdf"||text==="/cancel"){await env.DB.prepare("DELETE FROM hs_legacy_pdf_sessions WHERE user_id=?").bind(uid).run();await sendMessage(env,chatId,"تم إلغاء إعداد PDF.");return true;}
 if(["pdf_watermark_text","pdf_header_text","pdf_footer_text"].includes(session.operation)){
  const settings=parseWatermarkInput(text);
  if(!settings){await sendMessage(env,chatId,"صيغة النص غير صحيحة.\nأرسل النص فقط، أو استخدم:\nالنص | الصفحات | الشفافية 1-100 | أعلى/وسط/أسفل | يسار/وسط/يمين | الخط | الحجم | اللون #RRGGBB | الدوران 0-360 | فوق/تحت");return true;}
  let operation="pdf_watermark";
  if(session.operation==="pdf_header_text"){operation="pdf_header";if(text.split("|").length===1)Object.assign(settings,{transparency:100,vertical_position:"top",horizontal_position:"left",font_size:10,font_color:"#333333",layer:"above"});}
  if(session.operation==="pdf_footer_text"){operation="pdf_footer";if(text.split("|").length===1)Object.assign(settings,{transparency:100,vertical_position:"bottom",horizontal_position:"left",font_size:10,font_color:"#333333",layer:"above"});}
  await env.DB.prepare("UPDATE hs_legacy_pdf_sessions SET operation=?,files_json=?,expires_at=datetime('now','+10 minutes') WHERE user_id=?").bind(operation,JSON.stringify(settings),uid).run();
  await sendMessage(env,chatId,"تم حفظ النص وإعداداته. أرسل ملف PDF لتطبيقه.");
  return true;
 }
 const pages=normalizeDigits(text).replace(/[،؛\s]+/g,",");
 if(session.operation==="pdf_split_ranges"){
  if(!/^\d+(?:-\d+)?(?:,\d+(?:-\d+)?)*$/.test(pages)){await sendMessage(env,chatId,"صيغة النطاقات غير صحيحة. مثال: 1-3,4-6,7-9");return true;}
  await env.DB.prepare("UPDATE hs_legacy_pdf_sessions SET operation='pdf_split',files_json=?,expires_at=datetime('now','+10 minutes') WHERE user_id=?").bind(JSON.stringify({ranges:pages}),uid).run();
  await sendMessage(env,chatId,"تم حفظ نطاقات التقسيم "+pages+". أرسل ملف PDF.");
  return true;
 }
 if(session.operation==="pdf_reorder_pages"){
  if(!/^\d+(?:-\d+)?(?:,\d+(?:-\d+)?)*$/.test(pages)){await sendMessage(env,chatId,"صيغة الترتيب غير صحيحة. مثال: 3,1,2,5-6");return true;}
  await env.DB.prepare("UPDATE hs_legacy_pdf_sessions SET operation='pdf_reorder',files_json=?,expires_at=datetime('now','+10 minutes') WHERE user_id=?").bind(JSON.stringify({ranges:pages}),uid).run();
  await sendMessage(env,chatId,"تم حفظ ترتيب الصفحات "+pages+". أرسل ملف PDF.");
  return true;
 }
 if(!/^(?:\d+(?:-\d+)?|-\d+-end)(?:,(?:\d+(?:-\d+)?|-\d+-end))*$/i.test(pages)){await sendMessage(env,chatId,"صيغة الصفحات غير صحيحة. مثال: 2-4,6,8-9");return true;}
 await env.DB.prepare("UPDATE hs_legacy_pdf_sessions SET operation='pdf_remove',files_json=?,expires_at=datetime('now','+10 minutes') WHERE user_id=?").bind(JSON.stringify({remove_pages:pages}),uid).run();
 await sendMessage(env,chatId,"تم تحديد الصفحات "+pages+". أرسل ملف PDF لحذفها.");
 return true;
}

async function handleTextDocumentSession(env,message){
 const uid=String(message.from.id),chatId=message.chat.id,text=String(message.text||"").trim();
 const session=await env.DB.prepare("SELECT operation,files_json,(expires_at<=datetime('now')) expired FROM hs_legacy_pdf_sessions WHERE user_id=?").bind(uid).first();
 if(!session||!["text_docx","text_pdf"].includes(session.operation))return false;
 const toPdf=session.operation==="text_pdf",format=toPdf?"PDF":"Word";
 if(Number(session.expired)){await env.DB.prepare("DELETE FROM hs_legacy_pdf_sessions WHERE user_id=?").bind(uid).run();await sendMessage(env,chatId,"انتهت جلسة تحويل النص إلى "+format+". ابدأ من أدوات PDF مجددًا.");return true;}
 if(!await legacyFeatureEnabled(env.DB,"feature_pdf")){await env.DB.prepare("DELETE FROM hs_legacy_pdf_sessions WHERE user_id=?").bind(uid).run();await sendMessage(env,chatId,"أدوات PDF متوقفة مؤقتًا من الإدارة.");return true;}
 if(text==="/cancelpdf"||text==="/cancel"){await env.DB.prepare("DELETE FROM hs_legacy_pdf_sessions WHERE user_id=?").bind(uid).run();await sendMessage(env,chatId,"تم إلغاء تحويل النص إلى "+format+".");return true;}
 if(/^\/font\b/i.test(text)){
  const parts=text.replace(/^\/font\s+/i,"").trim().split(/\s+/),size=Number(normalizeDigits(parts.pop()||""));
  const font=parts.join(" "),allowed=["Arial","Calibri","Times New Roman","Tahoma"];
  if(!allowed.includes(font)||!Number.isInteger(size)||size<8||size>36){await sendMessage(env,chatId,"صيغة الخط: /font Arial 12\nالخطوط: Arial، Calibri، Times New Roman، Tahoma. الحجم من 8 إلى 36.");return true;}
  await env.DB.prepare("UPDATE hs_legacy_pdf_sessions SET files_json=?,expires_at=datetime('now','+10 minutes') WHERE user_id=?").bind(JSON.stringify({font,size}),uid).run();
  await sendMessage(env,chatId,"تم ضبط الخط "+font+" والحجم "+size+". أرسل النص الآن.");
  return true;
 }
 if(!text||text.length>20000){await sendMessage(env,chatId,"أرسل نصًا من 1 إلى 20000 حرف.");return true;}
 let options={font:"Arial",size:12};try{const saved=JSON.parse(session.files_json||"{}");if(saved&&typeof saved==="object"&&!Array.isArray(saved))options={...options,...saved};}catch{}
 try{
  const docx=createDocxFromText(text,options);
  let output=docx,mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",filename="text_document.docx";
  if(toPdf){
   if(!env.ILOVEAPI_SECRET_KEY){await sendMessage(env,chatId,"تحويل النص إلى PDF يحتاج سر ILOVEAPI_SECRET_KEY في إعدادات Preview.");return true;}
   output=await runILoveApiFiles(env,"officepdf",[{name:"text_document.docx",mime,bytes:docx}],{});
   const head=new Uint8Array(output);if(head.length<5||![37,80,68,70,45].every((x,i)=>head[i]===x))throw new Error("لم يُرجع iLoveAPI ملف PDF صالحًا.");
   mime="application/pdf";filename="text_document.pdf";
  }
  if(output.byteLength>45*1024*1024)throw new Error("حجم الملف الناتج يتجاوز 45 MB.");
  const form=new FormData();form.append("chat_id",String(chatId));form.append("document",new Blob([output],{type:mime}),filename);form.append("caption","✅ تم إنشاء "+format+". الخط: "+options.font+"، الحجم: "+options.size+".");
  const response=await fetch(TELEGRAM_API+"/bot"+env.TELEGRAM_BOT_TOKEN+"/sendDocument",{method:"POST",body:form});
  const result=await response.json();if(!response.ok||!result.ok)throw new Error("تعذر إرسال الملف الناتج إلى Telegram.");
  await env.DB.prepare("DELETE FROM hs_legacy_pdf_sessions WHERE user_id=?").bind(uid).run();
 }catch(error){await logLegacyError(env.DB,session.operation,error);await sendMessage(env,chatId,"تعذر إنشاء الملف: "+String(error.message||error).slice(0,300));}
 return true;
}


async function handleMessage(env, message) {
  if (!message?.chat?.id || !message?.from?.id || message.chat.type !== "private") return;
  const chatId = message.chat.id;
  const userId = message.from.id;
  const text = message.text || "";
  await rememberUser(env.DB, message.from);
  if(!await checkLegacyAccess(env,chatId,userId))return;
  await moveLegacyPanelToBottom(env,chatId,userId);
  if(await handleUaseUpload(env,message))return;
  if(await handlePdfUpload(env,message))return;
  if(await finishPdfBatch(env,message))return;
  if(await handlePdfOptionTextSession(env,message))return;
  if(await handleTextDocumentSession(env,message))return;
  if(await handleLegacyAdminInputMessage(env,message))return;
  if(await handleLegacyTaskInteractionMessage(env,message))return;

  const parsed = commandOf(text);
  if(parsed){
   const taskCommands=new Set(["add","tasks","legacy_tasks","filter","search","stats","edit","postpone","done","delete","remind","reminders"]);
   if(taskCommands.has(parsed.command)&&!await legacyFeatureEnabled(env.DB,"feature_tasks")){await sendMessage(env,chatId,"مدير المهام متوقف مؤقتًا من الإدارة.");return;}
   if(["pdf","docxpdf"].includes(parsed.command)&&!await legacyFeatureEnabled(env.DB,"feature_pdf")){await sendMessage(env,chatId,"أدوات PDF متوقفة مؤقتًا من الإدارة.");return;}
  }
  if (!parsed) {
    await sendMessage(env, chatId, "وصلتني رسالتك. استخدم /help لمعرفة الأوامر المتاحة حالياً.");
    return;
  }

  switch (parsed.command) {
    case "start":
    case "menu":
      if(parsed.argument.startsWith("uaseupload_")){if(!await legacyFeatureEnabled(env.DB,"feature_uase")){await sendMessage(env,chatId,"رفع الملفات إلى UASE متوقف مؤقتًا من الإدارة.");break;}await startUaseUpload(env,chatId,userId,parsed.argument.slice("uaseupload_".length));break;}
      await sendMessage(env,chatId,"هلا بيك في بوت مُساعد المهندس",await homeKeyboard(env));
      break;
    case "help":
      await sendHelp(env,chatId);
      break;
    case "admin": {
      if(!await isLegacyAdmin(env.DB,userId)){await sendMessage(env,chatId,"هذا الأمر مخصص للإدارة.");break;}
      await showLegacyAdminPanel(env,chatId);
      break;
    }
    case "status": {
      if(!await isLegacyAdmin(env.DB,userId)){await sendMessage(env,chatId,"هذا الأمر مخصص للإدارة.");break;}
      const [users,tasks,errors,admins]=await Promise.all([
       env.DB.prepare("SELECT COUNT(*) total,SUM(is_blocked) blocked FROM hs_legacy_users").first(),
       env.DB.prepare("SELECT COUNT(*) total,SUM(CASE WHEN is_done=0 THEN 1 ELSE 0 END) open FROM hs_legacy_tasks").first(),
       env.DB.prepare("SELECT COUNT(*) total FROM hs_legacy_errors").first(),
       env.DB.prepare("SELECT COUNT(*) total FROM hs_legacy_admins").first()
      ]);
      await sendMessage(env,chatId,"📊 حالة Hard Study\n\n👥 المستخدمون: "+(users.total||0)+"\n🚫 المحظورون: "+(users.blocked||0)+"\n🛡 المشرفون الإضافيون: "+(admins.total||0)+"\n📝 المهام: "+(tasks.total||0)+"\n⏳ غير مكتملة: "+(tasks.open||0)+"\n🧯 الأخطاء المسجلة: "+(errors.total||0));break;
    }
    case "users": {
      if(!await isLegacyAdmin(env.DB,userId)){await sendMessage(env,chatId,"هذا الأمر مخصص للإدارة.");break;}
      const rows=await env.DB.prepare("SELECT user_id,username,first_name,is_blocked,last_seen FROM hs_legacy_users ORDER BY last_seen DESC LIMIT 20").all();
      await sendMessage(env,chatId,rows.results.length?"👥 آخر المستخدمين:\n"+rows.results.map(x=>x.user_id+" | "+(x.first_name||"")+" @"+(x.username||"-")+" | "+(Number(x.is_blocked)?"محظور":"نشط")+" | "+(x.last_seen||"")).join("\n"):"لا يوجد مستخدمون مسجلون.");break;
    }
    case "admins": {
      if(!await isLegacyAdmin(env.DB,userId)){await sendMessage(env,chatId,"هذا الأمر مخصص للإدارة.");break;}
      const rows=await env.DB.prepare("SELECT user_id,role,added_by,added_at FROM hs_legacy_admins ORDER BY added_at").all();
      await sendMessage(env,chatId,"👮‍♂️ المشرفون:\nالمالك الأساسي: "+LEGACY_OWNER_ID+"\n"+(rows.results.map(x=>x.user_id+" | "+x.role+" | أضيف بواسطة "+x.added_by).join("\n")||"لا يوجد مشرفون إضافيون."));break;
    }
    case "settings": {
      if(!await isLegacyAdmin(env.DB,userId)){await sendMessage(env,chatId,"هذا الأمر مخصص للإدارة.");break;}
      const rows=await env.DB.prepare("SELECT setting_key,setting_value FROM hs_legacy_settings ORDER BY setting_key").all();
      await sendMessage(env,chatId,rows.results.length?("⚙️ إعدادات البوت:\n"+rows.results.map(x=>x.setting_key+" = "+String(x.setting_value).slice(0,180)).join("\n")):"لا توجد إعدادات مستوردة.");break;
    }
    case "setting": {
      if(!await isLegacyAdmin(env.DB,userId)){await sendMessage(env,chatId,"هذا الأمر مخصص للإدارة.");break;}
      const p=parsed.argument.split("|").map(x=>x.trim()),key=p[0],validation=validateLegacyAdminSetting(key,p.slice(1).join(" | "));
      if(!validation.ok){await sendMessage(env,chatId,"مفتاح غير مسموح أو قيمة غير صحيحة. راجع /admin.");break;}
      const value=validation.value;
      await env.DB.prepare("INSERT INTO hs_legacy_settings(setting_key,setting_value,updated_by,updated_at) VALUES(?,?,?,datetime('now')) ON CONFLICT(setting_key) DO UPDATE SET setting_value=excluded.setting_value,updated_by=excluded.updated_by,updated_at=datetime('now')").bind(key,value,String(userId)).run();
      await logLegacyAudit(env.DB,userId,"setting:"+key,value);await sendMessage(env,chatId,"✅ تم تحديث الإعداد "+key+".");break;
    }
    case "maintenance": {
      if(!await isLegacyAdmin(env.DB,userId)){await sendMessage(env,chatId,"هذا الأمر مخصص للإدارة.");break;}
      const value=parsed.argument.toLowerCase()==="on"?"1":parsed.argument.toLowerCase()==="off"?"0":null;
      if(value===null){await sendMessage(env,chatId,"استخدم /maintenance on أو /maintenance off");break;}
      await env.DB.prepare("INSERT INTO hs_legacy_settings(setting_key,setting_value,updated_by,updated_at) VALUES('maintenance_mode',?,?,datetime('now')) ON CONFLICT(setting_key) DO UPDATE SET setting_value=excluded.setting_value,updated_by=excluded.updated_by,updated_at=datetime('now')").bind(value,String(userId)).run();
      await logLegacyAudit(env.DB,userId,"maintenance",value);await sendMessage(env,chatId,value==="1"?"🛠 تم تفعيل وضع الصيانة.":"✅ تم إيقاف وضع الصيانة.");break;
    }
    case "block":
    case "unblock": {
      if(!await isLegacyAdmin(env.DB,userId)){await sendMessage(env,chatId,"هذا الأمر مخصص للإدارة.");break;}
      const target=parsed.argument.trim();
      if(!/^\d{3,20}$/.test(target)||target===LEGACY_OWNER_ID){await sendMessage(env,chatId,"معرّف المستخدم غير صالح أو لا يمكن تقييده.");break;}
      if(parsed.command==="block"&&await isLegacyAdmin(env.DB,target)){await sendMessage(env,chatId,"لا يمكن تقييد حساب مشرف.");break;}
      const blocked=parsed.command==="block"?1:0;
      await env.DB.prepare("INSERT INTO hs_legacy_users(user_id,is_blocked,first_seen,last_seen) VALUES(?,?,datetime('now'),datetime('now')) ON CONFLICT(user_id) DO UPDATE SET is_blocked=excluded.is_blocked").bind(target,blocked).run();
      await logLegacyAudit(env.DB,userId,parsed.command,target);await sendMessage(env,chatId,blocked?"🚫 تم تقييد المستخدم.":"✅ تم رفع التقييد.");break;
    }
    case "addadmin":
    case "removeadmin": {
      if(String(userId)!==LEGACY_OWNER_ID){await sendMessage(env,chatId,"إدارة المشرفين متاحة لمالك البوت فقط.");break;}
      const target=parsed.argument.trim();
      if(!/^\d{3,20}$/.test(target)||target===LEGACY_OWNER_ID){await sendMessage(env,chatId,"معرّف المستخدم غير صالح.");break;}
      if(parsed.command==="addadmin"){
       await env.DB.prepare("INSERT INTO hs_legacy_admins(user_id,role,added_by,added_at) VALUES(?,'admin',?,datetime('now')) ON CONFLICT(user_id) DO UPDATE SET role='admin'").bind(target,String(userId)).run();
      }else await env.DB.prepare("DELETE FROM hs_legacy_admins WHERE user_id=?").bind(target).run();
      await logLegacyAudit(env.DB,userId,parsed.command,target);await sendMessage(env,chatId,parsed.command==="addadmin"?"🛡 تمت إضافة المشرف.":"تم حذف المشرف.");break;
    }
    case "audit":
    case "errors": {
      if(!await isLegacyAdmin(env.DB,userId)){await sendMessage(env,chatId,"هذا الأمر مخصص للإدارة.");break;}
      if(parsed.command==="audit"){
       const rows=await env.DB.prepare("SELECT actor_id,action,details,created_at FROM hs_legacy_audit ORDER BY id DESC LIMIT 15").all();
       await sendMessage(env,chatId,rows.results.length?"📋 سجل التغييرات:\n"+rows.results.map(x=>x.created_at+" | "+x.actor_id+" | "+x.action+" | "+String(x.details).slice(0,120)).join("\n"):"لا توجد تغييرات مسجلة.");
      }else{
       const rows=await env.DB.prepare("SELECT source,message,created_at FROM hs_legacy_errors ORDER BY id DESC LIMIT 10").all();
       await sendMessage(env,chatId,rows.results.length?"🧯 سجل الأخطاء:\n"+rows.results.map(x=>x.created_at+" | "+x.source+" | "+String(x.message).slice(0,250)).join("\n"):"لا توجد أخطاء مسجلة.");
      }
      break;
    }
    case "pdf":
      await sendMessage(env,chatId,"📄 أدوات PDF وWord:",await pdfKeyboard(env));break;
    case "docxpdf":
      await startDocxPdf(env,chatId,userId);break;
    case "ping":
      await sendMessage(env, chatId, "🟢 Hard Study على Cloudflare يستقبل الرسائل بنجاح.");
      break;
    case "add": {
      if(!parsed.argument){await sendMessage(env,chatId,"اكتب المهمة بعد الأمر. مثال:\n/add مراجعة نظرية السيطرة / 2027-01-07 / 5");break;}
      let task;
      try { task=parseLegacyTaskInput(parsed.argument); }
      catch(error) { await sendMessage(env,chatId,error.message || "صيغة المهمة غير واضحة."); break; }
      const ins=await env.DB.prepare("INSERT INTO hs_legacy_tasks (user_id,title,due_text,priority,is_done,created_at) VALUES (?,?,?,?,0,datetime('now'))").bind(String(userId),task.title,task.due,task.priority).run();
      if(task.due) await syncTaskCalendar(env,userId,ins.meta.last_row_id,task.title,task.due);
      await listLegacyTasks(env,chatId,userId,"all","", "✅ أُضيفت المهمة الجديدة #"+ins.meta.last_row_id+".");break;
    }
    case "tasks": await listLegacyTasks(env,chatId,userId); break;
    case "legacy_tasks":
      await listLegacyTasks(env, chatId, userId);
      break;
    case "filter":
      await listLegacyTasks(env,chatId,userId,(parsed.argument||"all").toLowerCase());
      break;
    case "search":
      if(!parsed.argument) await sendMessage(env,chatId,"اكتب كلمة البحث. مثال: /search السيطرة");
      else await listLegacyTasks(env,chatId,userId,"all",parsed.argument);
      break;
    case "stats":
      await taskStats(env,chatId,userId);
      break;
    case "reminders": {
      const id=Number(normalizeDigits(parsed.argument));
      if(!Number.isSafeInteger(id)||id<1){await sendMessage(env,chatId,"الاستخدام: /reminders رقم_المهمة");break;}
      await showLegacyReminders(env,chatId,userId,id);break;
    }
    case "remind": {
      const p=parsed.argument.split("|").map(x=>x.trim()),id=Number(normalizeDigits(p[0])),duration=p[1]||"";
      const silent=p.slice(2).join(" ").includes("صامت")||p.slice(2).join(" ").toLowerCase().includes("silent")||/صامت|silent/i.test(p[1]||"");
      if(!Number.isSafeInteger(id)||id<1||!duration){await sendMessage(env,chatId,"الصيغة: /remind ID | 15 دقيقة | صامت\nالمدد المدعومة: دقائق، ساعات، أيام، أسابيع، أشهر، سنوات.");break;}
      const offset=parseReminderOffset(duration);
      if(!offset){await sendMessage(env,chatId,"لم أتعرف على المدة. مثال: 15 دقيقة أو ساعتان أو 3 أيام أو سنة.");break;}
      const task=await env.DB.prepare("SELECT due_text,is_done FROM hs_legacy_tasks WHERE id=? AND user_id=?").bind(id,String(userId)).first();
      if(!task){await sendMessage(env,chatId,"لم أعثر على المهمة ضمن مهامك.");break;}
      if(Number(task.is_done)||!task.due_text){await sendMessage(env,chatId,"أضف موعدًا للمهمة واجعلها غير مكتملة أولًا.");break;}
      const exists=await env.DB.prepare("SELECT id FROM hs_legacy_task_reminder_settings WHERE task_id=? AND user_id=? AND offset_minutes=? AND disable_notification=? LIMIT 1").bind(id,String(userId),offset,silent?1:0).first();
      if(exists){await sendMessage(env,chatId,"هذا التذكير موجود بالفعل.");break;}
      await env.DB.prepare("INSERT INTO hs_legacy_task_reminder_settings(task_id,user_id,offset_minutes,disable_notification,created_at) VALUES(?,?,?,?,datetime('now'))").bind(id,String(userId),offset,silent?1:0).run();
      await sendMessage(env,chatId,"🔔 تمت إضافة التذكير قبل الموعد بـ "+offset+" دقيقة"+(silent?" (صامت).":"." )+"\nسيُجدول تلقائيًا في دورة التذكير التالية.");
      await showLegacyReminders(env,chatId,userId,id);break;
    }
    case "edit": {
      const p=parsed.argument.split("|").map(x=>x.trim()),id=Number(normalizeDigits(p[0])),title=p[1],due=p[2]==="-"?"":normalizeDigits(p[2]),priority=Number(normalizeDigits(p[3]));
      if(!Number.isSafeInteger(id)||id<1||!title||p.length!==4||!(due===""||validTaskDue(due))||!Number.isInteger(priority)||priority<0||priority>5){await sendMessage(env,chatId,"صيغة التعديل:\n/edit ID | العنوان | YYYY-MM-DD أو - | الأهمية 0-5");break;}
      const result=await env.DB.prepare("UPDATE hs_legacy_tasks SET title=?,due_text=?,priority=? WHERE id=? AND user_id=?").bind(title.slice(0,500),due,priority,id,String(userId)).run();
      if(result.meta.changes){await syncTaskCalendar(env,userId,id,title.slice(0,500),due);await env.DB.prepare("DELETE FROM hs_legacy_task_reminder_queue WHERE task_id=? AND user_id=?").bind(id,String(userId)).run();await sendMessage(env,chatId,"✏️ تم تحديث المهمة #"+id+".");}else await sendMessage(env,chatId,"لم أعثر على المهمة ضمن مهامك.");
      break;
    }
    case "postpone": {
      const p=parsed.argument.split("|").map(x=>x.trim()),id=Number(normalizeDigits(p[0])),target=normalizeDigits(p[1]||"");
      if(!Number.isSafeInteger(id)||id<1||!target){await sendMessage(env,chatId,"صيغة التأجيل: /postpone ID | YYYY-MM-DD أو عدد الأيام");break;}
      const row=await env.DB.prepare("SELECT title,due_text FROM hs_legacy_tasks WHERE id=? AND user_id=?").bind(id,String(userId)).first();
      if(!row){await sendMessage(env,chatId,"لم أعثر على المهمة ضمن مهامك.");break;}
      let due=target;
      if(/^\d{1,3}$/.test(target)){const base=new Date((row.due_text?row.due_text.slice(0,10):baghdadDateText())+"T12:00:00Z");base.setUTCDate(base.getUTCDate()+Number(target));due=base.toISOString().slice(0,10)+(row.due_text.length>10?" "+row.due_text.slice(11,16):"");}
      if(!validTaskDue(due)){await sendMessage(env,chatId,"التاريخ غير صحيح.");break;}
      await env.DB.prepare("UPDATE hs_legacy_tasks SET due_text=? WHERE id=? AND user_id=?").bind(due,id,String(userId)).run();
      await syncTaskCalendar(env,userId,id,row.title,due);
      await env.DB.prepare("DELETE FROM hs_legacy_task_reminder_queue WHERE task_id=? AND user_id=?").bind(id,String(userId)).run();
      await sendMessage(env,chatId,"⏭️ تم تأجيل المهمة #"+id+" إلى "+due+".");break;
    }
    case "profile":
    case "legacy_profile":
      await listLegacyProfile(env,chatId,userId);break;
    case "setprofile": {
      const p=parsed.argument.split("|").map(x=>x.trim());
      if(p.length!==4||!p[0]){await sendMessage(env,chatId,"الصيغة: /setprofile الاسم | الجامعة | القسم | المرحلة");break;}
      await env.DB.prepare("INSERT INTO hs_legacy_profiles(user_id,full_name,university,department,stage,updated_at) VALUES(?,?,?,?,?,datetime('now')) ON CONFLICT(user_id) DO UPDATE SET full_name=excluded.full_name,university=excluded.university,department=excluded.department,stage=excluded.stage,updated_at=datetime('now')").bind(String(userId),p[0].slice(0,160),p[1].slice(0,160),p[2].slice(0,160),p[3].slice(0,80)).run();
      await sendMessage(env,chatId,"👤 تم حفظ ملفك الشخصي.");break;
    }
    case "notes":
    case "legacy_notes":
      await listLegacyNotes(env,chatId,userId);break;
    case "note": {
      const p=parsed.argument.split("|").map(x=>x.trim()),title=p.length>1?p.shift():"ملاحظة",body=p.join(" | ");
      if(!body){await sendMessage(env,chatId,"الصيغة: /note عنوان الملاحظة | نص الملاحظة");break;}
      await env.DB.prepare("INSERT INTO hs_legacy_notes(user_id,title,body,created_at) VALUES(?,?,?,datetime('now'))").bind(String(userId),title.slice(0,160)||"ملاحظة",body.slice(0,10000)).run();
      await sendMessage(env,chatId,"🗒️ حُفظت الملاحظة.");break;
    }
    case "delnote": {
      const id=Number(normalizeDigits(parsed.argument));if(!Number.isSafeInteger(id)||id<1){await sendMessage(env,chatId,"استخدم /delnote رقم_الملاحظة");break;}
      const r=await env.DB.prepare("DELETE FROM hs_legacy_notes WHERE id=? AND user_id=?").bind(id,String(userId)).run();
      await sendMessage(env,chatId,r.meta.changes?"🗑️ حُذفت الملاحظة.":"لم أعثر على الملاحظة.");break;
    }
    case "calendar":
    case "legacy_calendar":
      await listLegacyCalendar(env,chatId,userId);break;
    case "event": {
      const p=parsed.argument.split("|").map(x=>x.trim()),title=p[0]||"",due=normalizeDigits(p[1]||"");
      if(!title||!validTaskDue(due)){await sendMessage(env,chatId,"الصيغة: /event عنوان الحدث | YYYY-MM-DD أو YYYY-MM-DD HH:MM");break;}
      await env.DB.prepare("INSERT INTO hs_legacy_calendar(user_id,task_id,title,event_date,created_at) VALUES(?,NULL,?,?,datetime('now'))").bind(String(userId),title.slice(0,250),due).run();
      await sendMessage(env,chatId,"📅 أُضيف الحدث إلى تقويمك.");break;
    }
    case "delevent": {
      const id=Number(normalizeDigits(parsed.argument));if(!Number.isSafeInteger(id)||id<1){await sendMessage(env,chatId,"استخدم /delevent رقم_الحدث");break;}
      const r=await env.DB.prepare("DELETE FROM hs_legacy_calendar WHERE id=? AND user_id=? AND task_id IS NULL").bind(id,String(userId)).run();
      await sendMessage(env,chatId,r.meta.changes?"🗑️ حُذف الحدث.":"لم أعثر على الحدث.");break;
    }
    case "legacy_notes":
      await listLegacyNotes(env, chatId, userId);
      break;
    case "legacy_calendar":
      await listLegacyCalendar(env, chatId, userId);
      break;
    case "done":
    case "delete": {
      const id = Number.parseInt(normalizeDigits(parsed.argument), 10);
      if (!Number.isSafeInteger(id) || id < 1) {
        await sendMessage(env, chatId, `اكتب رقم المهمة بعد الأمر، مثال: /${parsed.command} 12`);
        break;
      }
      const sql = parsed.command === "done" ? "UPDATE hs_legacy_tasks SET is_done = 1 WHERE id = ? AND user_id = ?" : "DELETE FROM hs_legacy_tasks WHERE id = ? AND user_id = ?";
      const result = await env.DB.prepare(sql).bind(id, String(userId)).run();
      if (result.meta.changes && parsed.command === "delete") {
        await env.DB.prepare("DELETE FROM hs_legacy_calendar WHERE task_id = ? AND user_id = ?").bind(id, String(userId)).run();
        await env.DB.prepare("DELETE FROM hs_legacy_task_reminder_queue WHERE task_id = ? AND user_id = ?").bind(id, String(userId)).run();
        await env.DB.prepare("DELETE FROM hs_legacy_task_reminder_settings WHERE task_id = ? AND user_id = ?").bind(id, String(userId)).run();
        await env.DB.prepare("DELETE FROM hs_legacy_task_reminders WHERE task_id = ? AND user_id = ?").bind(id, String(userId)).run();
      }
      if (result.meta.changes && parsed.command === "done") {
        await env.DB.prepare("DELETE FROM hs_legacy_task_reminder_queue WHERE task_id = ? AND user_id = ?").bind(id, String(userId)).run();
      }
      await sendMessage(env, chatId, result.meta.changes
        ? (parsed.command === "done" ? "✅ تم إكمال المهمة." : "🗑️ تم حذف المهمة.")
        : "لم أعثر على مهمة بهذا الرقم ضمن مهامك.");
      break;
    }
    default:
      await sendMessage(env, chatId, "الأمر غير معروف. أرسل /help لعرض الأوامر المتاحة.");
  }
}

async function showLegacyAdminPanel(env,chatId){
 await sendMessage(env,chatId,"🛡 لوحة إدارة Hard Study\nاختر القسم المطلوب:",{inline_keyboard:[
  [{text:"📊 حالة النظام",callback_data:"legacy_admin_status"},{text:"🎛 الخصائص",callback_data:"legacy_admin_features"}],
  [{text:"👥 المستخدمون والصلاحيات",callback_data:"legacy_admin_users"}],
  [{text:"🖥 الواجهة والرسائل",callback_data:"legacy_admin_ui"},{text:"🕒 إعدادات النظام",callback_data:"legacy_admin_system"}],
  [{text:"📜 سجل التغييرات والأخطاء",callback_data:"legacy_admin_logs"}],
  [{text:"⬅️ القائمة الرئيسية",callback_data:"legacy_home"}]
 ]});
}
async function showLegacyAdminFeatures(env,chatId){
 const items=[["feature_tasks","📝 مدير المهام"],["feature_calculator","🧮 الحاسبة العلمية"],["feature_uase","🎓 منصة UASE"],["feature_pdf","📄 أدوات PDF"]];
 const rows=[];
 for(const [key,label] of items){const value=await env.DB.prepare("SELECT setting_value FROM hs_legacy_settings WHERE setting_key=?").bind(key).first();rows.push([{text:(value?.setting_value==="0"?"🔴 ":"🟢 ")+label,callback_data:"legacy_admin_toggle:"+key}]);}
 rows.push([{text:"⬅️ الإدارة",callback_data:"legacy_admin_home"}]);
 await sendMessage(env,chatId,"🎛 الخصائص\nاضغط على أي خاصية لتفعيلها أو إيقافها. التغيير فوري.",{inline_keyboard:rows});
}
async function showLegacyAdminUsers(env,chatId){
 await sendMessage(env,chatId,"👥 المستخدمون والصلاحيات\nاختر الإجراء:",{inline_keyboard:[
  [{text:"➕ إضافة مشرف",callback_data:"legacy_admin_input:add_admin"},{text:"➖ إزالة مشرف",callback_data:"legacy_admin_input:remove_admin"}],
  [{text:"🚫 حظر مستخدم",callback_data:"legacy_admin_input:block_user"},{text:"✅ رفع الحظر",callback_data:"legacy_admin_input:unblock_user"}],
  [{text:"📋 قائمة المشرفين",callback_data:"legacy_admin_admins"},{text:"👤 آخر المستخدمين",callback_data:"legacy_admin_users_list"}],
  [{text:"⬅️ الإدارة",callback_data:"legacy_admin_home"}]
 ]});
}
async function showLegacyAdminUi(env,chatId){
 await sendMessage(env,chatId,"🖥 الواجهة والرسائل\nاختر النص أو اسم الزر الذي تريد تعديله:",{inline_keyboard:[
  [{text:"✏️ رسالة الترحيب",callback_data:"legacy_admin_input:setting:welcome_text"}],
  [{text:"📝 اسم زر المهام",callback_data:"legacy_admin_input:setting:label_tasks"},{text:"🧮 اسم زر الحاسبة",callback_data:"legacy_admin_input:setting:label_calculator"}],
  [{text:"🎓 اسم زر المنصة",callback_data:"legacy_admin_input:setting:label_uase"},{text:"📄 اسم زر PDF",callback_data:"legacy_admin_input:setting:label_pdf"}],
  [{text:"🔗 رابط PDF إلى Word",callback_data:"legacy_admin_input:setting:ilovepdf_url"}],
  [{text:"⬅️ الإدارة",callback_data:"legacy_admin_home"}]
 ]});
}
async function showLegacyAdminSystem(env,chatId){
 const tz=await env.DB.prepare("SELECT setting_value FROM hs_legacy_settings WHERE setting_key='timezone'").first();
 const hour=await env.DB.prepare("SELECT setting_value FROM hs_legacy_settings WHERE setting_key='default_reminder_hour'").first();
 const maintenance=await env.DB.prepare("SELECT setting_value FROM hs_legacy_settings WHERE setting_key='maintenance_mode'").first();
 const maxPdf=await env.DB.prepare("SELECT setting_value FROM hs_legacy_settings WHERE setting_key='max_pdf_mb'").first();
 await sendMessage(env,chatId,"🕒 إعدادات النظام\nالمنطقة الزمنية: "+(tz?.setting_value||"Asia/Baghdad")+"\nساعة التذكير الافتراضية: "+(hour?.setting_value||"9")+":00\nالصيانة: "+(maintenance?.setting_value==="1"?"مفعّلة":"متوقفة")+"\nحد PDF: "+(maxPdf?.setting_value||"19")+" MB",{inline_keyboard:[
  [{text:"🌍 تغيير المنطقة الزمنية",callback_data:"legacy_admin_input:setting:timezone"}],
  [{text:"⏰ تغيير ساعة التذكير",callback_data:"legacy_admin_input:setting:default_reminder_hour"}],
  [{text:maintenance?.setting_value==="1"?"🟢 إيقاف الصيانة":"🛠 تفعيل الصيانة",callback_data:"legacy_admin_maintenance"}],
  [{text:"💬 رسالة الصيانة",callback_data:"legacy_admin_input:setting:maintenance_message"}],
  [{text:"📄 حد حجم PDF",callback_data:"legacy_admin_input:setting:max_pdf_mb"}],
  [{text:"⬅️ الإدارة",callback_data:"legacy_admin_home"}]
 ]});
}
async function showLegacyAdminStatus(env,chatId){
 const [users,blocked,admins,tasks,errors,maintenance]=await Promise.all([
  env.DB.prepare("SELECT COUNT(*) total FROM hs_legacy_users").first(),
  env.DB.prepare("SELECT COUNT(*) total FROM hs_legacy_users WHERE is_blocked=1").first(),
  env.DB.prepare("SELECT COUNT(*) total FROM hs_legacy_admins").first(),
  env.DB.prepare("SELECT COUNT(*) total FROM hs_legacy_tasks").first(),
  env.DB.prepare("SELECT COUNT(*) total FROM hs_legacy_errors").first(),
  env.DB.prepare("SELECT setting_value FROM hs_legacy_settings WHERE setting_key='maintenance_mode'").first()
 ]);
 await sendMessage(env,chatId,"📊 حالة النظام\n\n👥 المستخدمون: "+Number(users?.total||0)+"\n🚫 المحظورون: "+Number(blocked?.total||0)+"\n🛡 المشرفون الإضافيون: "+Number(admins?.total||0)+"\n📝 المهام: "+Number(tasks?.total||0)+"\n⚠️ الأخطاء: "+Number(errors?.total||0)+"\n🛠 الصيانة: "+(maintenance?.setting_value==="1"?"مفعّلة":"متوقفة"),{inline_keyboard:[[{text:"🔄 تحديث",callback_data:"legacy_admin_status"},{text:"⬅️ الإدارة",callback_data:"legacy_admin_home"}]]});
}
async function showLegacyAdminLogs(env,chatId){
 const [audit,errors]=await Promise.all([
  env.DB.prepare("SELECT actor_id,action,details,created_at FROM hs_legacy_audit ORDER BY id DESC LIMIT 8").all(),
  env.DB.prepare("SELECT source,message,created_at FROM hs_legacy_errors ORDER BY id DESC LIMIT 5").all()
 ]);
 const lines=["📜 سجل التغييرات والأخطاء","","آخر التغييرات:"];
 lines.push(...(audit.results||[]).map(x=>x.created_at+" | "+x.actor_id+" | "+x.action+" | "+String(x.details).slice(0,90)));
 if(!audit.results?.length)lines.push("لا توجد تغييرات.");
 lines.push("","آخر الأخطاء:");
 lines.push(...(errors.results||[]).map(x=>x.created_at+" | "+x.source+" | "+String(x.message).slice(0,130)));
 if(!errors.results?.length)lines.push("لا توجد أخطاء.");
 await sendMessage(env,chatId,lines.join("\n").slice(0,3900),{inline_keyboard:[[{text:"⬅️ الإدارة",callback_data:"legacy_admin_home"}]]});
}
async function showLegacyAdminLists(env,chatId,kind){
 if(kind==="admins"){
  const rows=await env.DB.prepare("SELECT user_id,role,added_by,added_at FROM hs_legacy_admins ORDER BY added_at").all();
  await sendMessage(env,chatId,"👮‍♂️ المشرفون:\nالمالك الأساسي: "+LEGACY_OWNER_ID+"\n"+((rows.results||[]).map(x=>x.user_id+" | "+x.role+" | أضيف بواسطة "+x.added_by).join("\n")||"لا يوجد مشرفون إضافيون."),{inline_keyboard:[[{text:"⬅️ المستخدمون",callback_data:"legacy_admin_users"}]]});
 }else{
  const rows=await env.DB.prepare("SELECT user_id,username,first_name,is_blocked,last_seen FROM hs_legacy_users ORDER BY last_seen DESC LIMIT 15").all();
  await sendMessage(env,chatId,(rows.results||[]).length?"👥 آخر المستخدمين:\n"+rows.results.map(x=>x.user_id+" | "+(x.first_name||"")+" @"+(x.username||"-")+" | "+(Number(x.is_blocked)?"محظور":"نشط")+" | "+(x.last_seen||"")).join("\n"):"لا يوجد مستخدمون مسجلون.",{inline_keyboard:[[{text:"⬅️ المستخدمون",callback_data:"legacy_admin_users"}]]});
 }
}
function validateLegacyAdminSetting(key,raw){
 const allowed=new Set(["welcome_text","maintenance_message","feature_tasks","feature_calculator","feature_uase","feature_pdf","label_tasks","label_calculator","label_uase","label_pdf","timezone","default_reminder_hour","max_pdf_mb","ilovepdf_url"]);
 if(!allowed.has(key))return {ok:false,error:"unknown_key"};
 let value=String(raw??"").trim();
 if(!value||value.length>1000)return {ok:false,error:"empty_or_long"};
 if(key==="default_reminder_hour"||key==="max_pdf_mb"||key.startsWith("feature_"))value=normalizeDigits(value);
 if(key.startsWith("feature_")&&!["0","1"].includes(value))return {ok:false,error:"feature_value"};
 if(key==="default_reminder_hour"&&(!/^\d{1,2}$/.test(value)||Number(value)>23))return {ok:false,error:"hour"};
 if(key==="max_pdf_mb"&&(!/^\d{1,2}$/.test(value)||Number(value)<1||Number(value)>19))return {ok:false,error:"pdf_size"};
 if(key.startsWith("label_")&&value.length>100)return {ok:false,error:"label_length"};
 if(key==="timezone"){try{new Intl.DateTimeFormat("en-US",{timeZone:value}).format(new Date());}catch{return {ok:false,error:"timezone"};}}
 if(key==="ilovepdf_url"){
  try{const url=new URL(value);if(url.protocol!=="https:"||(url.hostname!=="ilovepdf.com"&&!url.hostname.endsWith(".ilovepdf.com")))return {ok:false,error:"url"};}
  catch{return {ok:false,error:"url"};}
 }
 return {ok:true,value};
}
async function startLegacyAdminInput(env,chatId,userId,action,key=""){
 await env.DB.prepare("INSERT INTO hs_legacy_admin_sessions(user_id,action,target_key,created_at,expires_at) VALUES(?,?,?,datetime('now'),datetime('now','+10 minutes')) ON CONFLICT(user_id) DO UPDATE SET action=excluded.action,target_key=excluded.target_key,created_at=datetime('now'),expires_at=datetime('now','+10 minutes')").bind(String(userId),action,key).run();
 const prompts={add_admin:"أرسل Telegram ID للمشرف الجديد.",remove_admin:"أرسل Telegram ID للمشرف المراد حذفه.",block_user:"أرسل Telegram ID للمستخدم المراد حظره.",unblock_user:"أرسل Telegram ID للمستخدم المراد رفع الحظر عنه."};
 await sendMessage(env,chatId,action==="setting"?"أرسل القيمة الجديدة للإعداد "+key+".\nأرسل /cancel لإلغاء العملية.":(prompts[action]+"\nأرسل /cancel لإلغاء العملية."));
}
async function handleLegacyAdminCallback(env,callback){
 const data=callback.data||"",chatId=callback.message.chat.id,userId=callback.from.id;
 if(!await isLegacyAdmin(env.DB,userId)){await answerCallback(env,callback.id,"لا تملك صلاحية الإدارة.");return;}
 await answerCallback(env,callback.id);
 if(data==="legacy_admin_home")return showLegacyAdminPanel(env,chatId);
 if(data==="legacy_admin_maintenance"){
  const current=await env.DB.prepare("SELECT setting_value FROM hs_legacy_settings WHERE setting_key='maintenance_mode'").first();
  const value=current?.setting_value==="1"?"0":"1";
  await env.DB.prepare("INSERT INTO hs_legacy_settings(setting_key,setting_value,updated_by,updated_at) VALUES('maintenance_mode',?,?,datetime('now')) ON CONFLICT(setting_key) DO UPDATE SET setting_value=excluded.setting_value,updated_by=excluded.updated_by,updated_at=datetime('now')").bind(value,String(userId)).run();
  await logLegacyAudit(env.DB,userId,"maintenance",value);
  return showLegacyAdminSystem(env,chatId);
 }
 if(data==="legacy_admin_status")return showLegacyAdminStatus(env,chatId);
 if(data==="legacy_admin_features")return showLegacyAdminFeatures(env,chatId);
 if(data==="legacy_admin_users")return showLegacyAdminUsers(env,chatId);
 if(data==="legacy_admin_ui")return showLegacyAdminUi(env,chatId);
 if(data==="legacy_admin_system")return showLegacyAdminSystem(env,chatId);
 if(data==="legacy_admin_logs")return showLegacyAdminLogs(env,chatId);
 if(data==="legacy_admin_admins")return showLegacyAdminLists(env,chatId,"admins");
 if(data==="legacy_admin_users_list")return showLegacyAdminLists(env,chatId,"users");
 const toggle=data.match(/^legacy_admin_toggle:(feature_(tasks|calculator|uase|pdf))$/);
 if(toggle){
  const current=await env.DB.prepare("SELECT setting_value FROM hs_legacy_settings WHERE setting_key=?").bind(toggle[1]).first();
  const value=current?.setting_value==="0"?"1":"0";
  await env.DB.prepare("INSERT INTO hs_legacy_settings(setting_key,setting_value,updated_by,updated_at) VALUES(?,?,?,datetime('now')) ON CONFLICT(setting_key) DO UPDATE SET setting_value=excluded.setting_value,updated_by=excluded.updated_by,updated_at=datetime('now')").bind(toggle[1],value,String(userId)).run();
  await logLegacyAudit(env.DB,userId,"toggle_"+toggle[1],value);
  return showLegacyAdminFeatures(env,chatId);
 }
 const input=data.match(/^legacy_admin_input:(add_admin|remove_admin|block_user|unblock_user)$/);
 if(input)return startLegacyAdminInput(env,chatId,userId,input[1]);
 const setting=data.match(/^legacy_admin_input:setting:([a-z_]+)$/);
 if(setting)return startLegacyAdminInput(env,chatId,userId,"setting",setting[1]);
}
async function handleLegacyAdminInputMessage(env,message){
 const uid=String(message.from.id),chatId=message.chat.id,text=String(message.text||"").trim();
 const session=await env.DB.prepare("SELECT action,target_key,(expires_at<=datetime('now')) expired FROM hs_legacy_admin_sessions WHERE user_id=?").bind(uid).first();
 if(!session)return false;
 if(Number(session.expired)||!await isLegacyAdmin(env.DB,uid)){await env.DB.prepare("DELETE FROM hs_legacy_admin_sessions WHERE user_id=?").bind(uid).run();await sendMessage(env,chatId,"انتهت جلسة الإدارة أو لم تعد تملك صلاحيتها.");return true;}
 if(text==="/cancel"){await env.DB.prepare("DELETE FROM hs_legacy_admin_sessions WHERE user_id=?").bind(uid).run();await sendMessage(env,chatId,"تم إلغاء العملية الإدارية.");return true;}
 if(!text||text.length>1000){await sendMessage(env,chatId,"القيمة فارغة أو طويلة جدًا. أرسل قيمة صحيحة أو /cancel.");return true;}
 let action=session.action,target=normalizeDigits(text);
 if(action==="setting"){
  const key=session.target_key,validation=validateLegacyAdminSetting(key,text);
  if(!validation.ok){await sendMessage(env,chatId,"القيمة غير صالحة لهذا الإعداد. راجع الصيغة المطلوبة أو أرسل /cancel.");return true;}
  const value=validation.value;
  await env.DB.prepare("INSERT INTO hs_legacy_settings(setting_key,setting_value,updated_by,updated_at) VALUES(?,?,?,datetime('now')) ON CONFLICT(setting_key) DO UPDATE SET setting_value=excluded.setting_value,updated_by=excluded.updated_by,updated_at=datetime('now')").bind(key,value,String(uid)).run();
  await logLegacyAudit(env.DB,uid,"setting_"+key,value);
  await env.DB.prepare("DELETE FROM hs_legacy_admin_sessions WHERE user_id=?").bind(uid).run();
  await sendMessage(env,chatId,"✅ تم تحديث الإعداد "+key+".");
  await showLegacyAdminPanel(env,chatId);
  return true;
 }
 if(!/^\d{3,20}$/.test(target)){await sendMessage(env,chatId,"معرّف Telegram غير صالح. أرسل أرقامًا فقط.");return true;}
 if(target===LEGACY_OWNER_ID&&(action==="remove_admin"||action==="block_user"||action==="unblock_user")){await sendMessage(env,chatId,"لا يمكن تنفيذ هذا الإجراء على المالك الأساسي.");return true;}
 if(action==="add_admin"){
  if(target===LEGACY_OWNER_ID){await sendMessage(env,chatId,"المالك الأساسي مشرف أصلًا.");return true;}
  await env.DB.prepare("INSERT INTO hs_legacy_admins(user_id,role,added_by,added_at) VALUES(?,'admin',?,datetime('now')) ON CONFLICT(user_id) DO UPDATE SET role='admin',added_by=excluded.added_by").bind(target,uid).run();
 }else if(action==="remove_admin"){
  await env.DB.prepare("DELETE FROM hs_legacy_admins WHERE user_id=?").bind(target).run();
 }else if(action==="block_user"){
  if(await isLegacyAdmin(env.DB,target)){await sendMessage(env,chatId,"لا يمكن حظر حساب مشرف.");return true;}
  await env.DB.prepare("INSERT INTO hs_legacy_users(user_id,is_blocked,first_seen,last_seen) VALUES(?,1,datetime('now'),datetime('now')) ON CONFLICT(user_id) DO UPDATE SET is_blocked=1").bind(target).run();
 }else if(action==="unblock_user"){
  await env.DB.prepare("INSERT INTO hs_legacy_users(user_id,is_blocked,first_seen,last_seen) VALUES(?,0,datetime('now'),datetime('now')) ON CONFLICT(user_id) DO UPDATE SET is_blocked=0").bind(target).run();
 }
 await logLegacyAudit(env.DB,uid,action,target);
 await env.DB.prepare("DELETE FROM hs_legacy_admin_sessions WHERE user_id=?").bind(uid).run();
 await sendMessage(env,chatId,"✅ تم تنفيذ العملية على المستخدم "+target+".");
 await showLegacyAdminPanel(env,chatId);
 return true;
}

async function handleCallback(env, callback) {
  if (!callback?.id || !callback?.from?.id || !callback?.message?.chat?.id || callback.message.chat.type !== "private") return;
  const data=callback.data||"";
  if((data.startsWith("legacy_filter:")||data==="legacy_stats"||data.startsWith("legacy_reminders:")||data.startsWith("legacy_reminder_")||data.startsWith("legacy_task_")||/^legacy_(toggle|delete):/.test(data)||data==="legacy_home_tasks")&&!await legacyFeatureEnabled(env.DB,"feature_tasks")){await answerCallback(env,callback.id,"مدير المهام متوقف.");await sendMessage(env,callback.message.chat.id,"مدير المهام متوقف مؤقتًا من الإدارة.");return;}
  if((data==="legacy_pdf_menu"||data==="legacy_pdf_docx"||data==="legacy_pdf_text_docx"||data==="legacy_pdf_text_pdf"||data==="legacy_pdf_docx_text"||data.startsWith("legacy_pdf_rotate_")||data.startsWith("legacy_pdf_op_"))&&!await legacyFeatureEnabled(env.DB,"feature_pdf")){await answerCallback(env,callback.id,"أدوات PDF متوقفة.");await sendMessage(env,callback.message.chat.id,"أدوات PDF متوقفة مؤقتًا من الإدارة.");return;}
  if(data.startsWith("uase_upload_")&&!await legacyFeatureEnabled(env.DB,"feature_uase")){await answerCallback(env,callback.id,"رفع UASE متوقف.");await sendMessage(env,callback.message.chat.id,"رفع الملفات إلى UASE متوقف مؤقتًا من الإدارة.");return;}

  if(!await checkLegacyAccess(env,callback.message.chat.id,callback.from.id)){await answerCallback(env,callback.id,"غير مسموح.");return;}
  if(data.startsWith("legacy_admin_")){await handleLegacyAdminCallback(env,callback);return;}
  if(data==="uase_upload_finish"){await answerCallback(env,callback.id);try{await finishUaseUpload(env,callback.message.chat.id,callback.from.id);}catch(error){await logLegacyError(env.DB,"uase_upload_finish",error);await sendMessage(env,callback.message.chat.id,"تعذر إنهاء الجلسة: "+String(error.message||error).slice(0,400));}return;}
  if(data==="uase_upload_cancel"){await env.DB.prepare("DELETE FROM hs_legacy_upload_sessions WHERE user_id=?").bind(String(callback.from.id)).run();await answerCallback(env,callback.id,"أُلغيت جلسة الرفع.");await sendMessage(env,callback.message.chat.id,"تم إلغاء جلسة الرفع.",await homeKeyboard(env));return;}
  if(data==="legacy_home"){await answerCallback(env,callback.id);await sendMessage(env,callback.message.chat.id,"هلا بيك في بوت مُساعد المهندس",await homeKeyboard(env));return;}
  if(data==="legacy_pdf_menu"){await answerCallback(env,callback.id);await sendMessage(env,callback.message.chat.id,"📄 أدوات PDF وWord:",await pdfKeyboard(env));return;}
  if(data==="legacy_pdf_docx"){await answerCallback(env,callback.id);await startDocxPdf(env,callback.message.chat.id,callback.from.id);return;}
  if(data==="legacy_pdf_text_docx"){await answerCallback(env,callback.id);await startTextDocx(env,callback.message.chat.id,callback.from.id);return;}
  if(data==="legacy_pdf_text_pdf"){await answerCallback(env,callback.id);await startTextPdf(env,callback.message.chat.id,callback.from.id);return;}
  if(data==="legacy_pdf_docx_text"){await answerCallback(env,callback.id);await startDocxText(env,callback.message.chat.id,callback.from.id);return;}
  const rotateChoice=data.match(/^legacy_pdf_rotate_(90|180|270)$/);
  if(rotateChoice){
   await env.DB.prepare("UPDATE hs_legacy_pdf_sessions SET operation='pdf_rotate',files_json=?,expires_at=datetime('now','+10 minutes') WHERE user_id=?").bind(JSON.stringify({rotate:Number(rotateChoice[1])}),String(callback.from.id)).run();
   await answerCallback(env,callback.id,"تم اختيار "+rotateChoice[1]+" درجة.");
   await sendMessage(env,callback.message.chat.id,"أرسل ملف PDF لتدويره "+rotateChoice[1]+" درجة.");
   return;
  }
  const pdfOperation=data.match(/^legacy_pdf_op_(compress|ocr|images|text|split|repair|pdfa|pagenum|markdown|merge|imagespdf|rotate|watermark|remove|reorder|header|footer)$/);
  if(pdfOperation){await answerCallback(env,callback.id);await startPdfOperation(env,callback.message.chat.id,callback.from.id,pdfOperation[1]);return;}
  if(data==="legacy_pdf_cancel"){await env.DB.prepare("DELETE FROM hs_legacy_pdf_sessions WHERE user_id=?").bind(String(callback.from.id)).run();await env.DB.prepare("DELETE FROM hs_legacy_pdf_batch_files WHERE user_id=?").bind(String(callback.from.id)).run();await answerCallback(env,callback.id,"تم إلغاء التحويل.");await sendMessage(env,callback.message.chat.id,"أُلغيت جلسة التحويل.",await homeKeyboard(env));return;}
  if(data==="legacy_home_tasks"){await answerCallback(env,callback.id);await listLegacyTasks(env,callback.message.chat.id,callback.from.id);return;}
  if(data==="legacy_help"){await answerCallback(env,callback.id);await sendHelp(env,callback.message.chat.id);return;}

  if(data==="legacy_task_add"){await answerCallback(env,callback.id);await startLegacyTaskAdd(env,callback.message.chat.id,callback.from.id);return;}
  const taskEdit=data.match(/^legacy_task_edit:(\d+)$/);
  if(taskEdit){await answerCallback(env,callback.id);await startLegacyTaskInteraction(env,callback.message.chat.id,callback.from.id,Number(taskEdit[1]),"edit");return;}
  const taskPostpone=data.match(/^legacy_task_postpone:(\d+)$/);
  if(taskPostpone){await answerCallback(env,callback.id);await startLegacyTaskInteraction(env,callback.message.chat.id,callback.from.id,Number(taskPostpone[1]),"postpone");return;}
  const reminderMenu=data.match(/^legacy_reminders:(\d+)$/);
  if(reminderMenu){await answerCallback(env,callback.id);await showLegacyReminders(env,callback.message.chat.id,callback.from.id,Number(reminderMenu[1]));return;}
  const reminderAdd=data.match(/^legacy_reminder_add:(\d+)$/);
  if(reminderAdd){await answerCallback(env,callback.id);await sendMessage(env,callback.message.chat.id,"لإضافة تذكير أرسل:\n/remind "+reminderAdd[1]+" | 15 دقيقة | صامت\nاحذف كلمة (صامت) إذا أردت إشعارًا عاديًا.\nتدعم الدقائق والساعات والأيام والأسابيع والأشهر والسنوات.");return;}
  const reminderDelete=data.match(/^legacy_reminder_del:(\d+):(\d+)$/);
  if(reminderDelete){
   const taskId=Number(reminderDelete[1]),settingId=Number(reminderDelete[2]);
   const result=await env.DB.prepare("DELETE FROM hs_legacy_task_reminder_settings WHERE id=? AND task_id=? AND user_id=?").bind(settingId,taskId,String(callback.from.id)).run();
   if(result.meta.changes)await env.DB.prepare("DELETE FROM hs_legacy_task_reminder_queue WHERE setting_id=? AND task_id=? AND user_id=?").bind(settingId,taskId,String(callback.from.id)).run();
   await answerCallback(env,callback.id,result.meta.changes?"تم حذف التذكير.":"التذكير غير موجود.");
   await showLegacyReminders(env,callback.message.chat.id,callback.from.id,taskId);return;
  }
  const filter=data.match(/^legacy_filter:(all|open|done|overdue|today|upcoming|no_date|no_priority|priority:[1-5])$/);
  if(filter){await answerCallback(env,callback.id);await listLegacyTasks(env,callback.message.chat.id,callback.from.id,filter[1]);return;}
  if(data==="legacy_stats"){await answerCallback(env,callback.id);await taskStats(env,callback.message.chat.id,callback.from.id);return;}
  const match=data.match(/^legacy_(toggle|delete):(\d+)$/);
  if(!match){await answerCallback(env,callback.id,"هذا الإجراء غير متاح.");return;}
  const id=Number(match[2]),action=match[1],uid=String(callback.from.id);
  const sql=action==="toggle"?"UPDATE hs_legacy_tasks SET is_done=1-is_done WHERE id=? AND user_id=?":"DELETE FROM hs_legacy_tasks WHERE id=? AND user_id=?";
  const result=await env.DB.prepare(sql).bind(id,uid).run();
  if(action==="delete"&&result.meta.changes){
    await env.DB.prepare("DELETE FROM hs_legacy_calendar WHERE task_id=? AND user_id=?").bind(id,uid).run();
    await env.DB.prepare("DELETE FROM hs_legacy_task_reminder_queue WHERE task_id=? AND user_id=?").bind(id,uid).run();
    await env.DB.prepare("DELETE FROM hs_legacy_task_reminder_settings WHERE task_id=? AND user_id=?").bind(id,uid).run();
    await env.DB.prepare("DELETE FROM hs_legacy_task_reminders WHERE task_id=? AND user_id=?").bind(id,uid).run();
  }
  if(action==="toggle"&&result.meta.changes){
    await env.DB.prepare("DELETE FROM hs_legacy_task_reminder_queue WHERE task_id=? AND user_id=? AND EXISTS (SELECT 1 FROM hs_legacy_tasks WHERE id=? AND user_id=? AND is_done=1)").bind(id,uid,id,uid).run();
  }
  await answerCallback(env,callback.id,result.meta.changes?(action==="toggle"?"تم تحديث حالة المهمة.":"تم حذف المهمة."):"المهمة غير موجودة.");
  await listLegacyTasks(env,callback.message.chat.id,callback.from.id);
}

async function handleUpdate(env, update) {
  if (update.message) return handleMessage(env, update.message);
  if (update.edited_message) return;
  if (update.callback_query) return handleCallback(env, update.callback_query);
}

async function claimUpdate(db, updateId) {
  // Claim once. A stale claim can be retried after five minutes if an execution was interrupted.
  const claim = await db.prepare(
    `INSERT INTO hs_processed_updates (update_id, status, started_at)
     VALUES (?, 'processing', CURRENT_TIMESTAMP)
     ON CONFLICT(update_id) DO UPDATE SET
       status = 'processing',
       started_at = CURRENT_TIMESTAMP,
       processed_at = NULL
     WHERE hs_processed_updates.status = 'failed'
        OR (
          hs_processed_updates.status = 'processing'
          AND hs_processed_updates.started_at <= datetime('now', '-5 minutes')
        )
     RETURNING update_id`,
  ).bind(updateId).first();
  return Boolean(claim);
}

export default {
  async scheduled(controller, env, ctx) {
    ctx.waitUntil(processLegacyReminders(env).catch(async error=>{console.error("Scheduled reminder cycle failed:",error?.message||"unknown");await logLegacyError(env.DB,"reminder_scheduler",error);}));
  },
  async fetch(request, env) {
    const url = new URL(request.url);

    if (request.method === "GET" && url.pathname === "/") {
      return json({
        service: "Hard Study Telegram Worker",
        status: "online",
        webhook: "POST /telegram/webhook",
      });
    }

    if (url.pathname === "/setup-webhook" && request.method === "GET") {
      return new Response(`<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><title>Hard Study setup</title><main style="font:16px system-ui;max-width:420px;margin:12vh auto;padding:20px"><h2>إعداد اتصال Hard Study</h2><p>أدخل رمز الإعداد الذي ستضيفه في Cloudflare Secrets.</p><input id="key" type="password" autocomplete="off" placeholder="رمز الإعداد" style="box-sizing:border-box;width:100%;padding:12px"><button id="go" style="margin-top:12px;padding:12px;width:100%">تسجيل Webhook</button><pre id="out" style="white-space:pre-wrap"></pre><script>document.getElementById('go').onclick=async()=>{const out=document.getElementById('out');out.textContent='جارٍ التسجيل...';try{const r=await fetch('/setup-webhook',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({key:document.getElementById('key').value})});out.textContent=JSON.stringify(await r.json(),null,2)}catch(e){out.textContent='تعذر الاتصال: '+e.message}}</script></main>`, { headers: { "content-type": "text/html; charset=utf-8" } });
    }

    if (url.pathname === "/setup-webhook" && request.method === "POST") {
      // Fail closed by default. Explicitly enable webhook registration only on the intended production Worker.
      if (env.WEBHOOK_SETUP_ENABLED !== "true") {
        return json({ ok: false, error: "Webhook setup is disabled for this Worker environment" }, 403);
      }
      const missing = ["WEBHOOK_SETUP_SECRET", "TELEGRAM_BOT_TOKEN", "TELEGRAM_WEBHOOK_SECRET"]
        .filter((name) => !env[name]);
      if (missing.length) {
        return json({ ok: false, error: "Worker is missing required runtime secrets", missing }, 503);
      }
      let body;
      try { body = await request.json(); } catch { return json({ ok: false, error: "Invalid JSON" }, 400); }
      if (!safeEqual(body?.key || "", env.WEBHOOK_SETUP_SECRET)) {
        return json({ ok: false, error: "رمز الإعداد غير صحيح" }, 403);
      }
      try {
        const result = await telegram(env, "setWebhook", {
          url: new URL("/telegram/webhook", request.url).toString(),
          secret_token: env.TELEGRAM_WEBHOOK_SECRET,
          allowed_updates: ["message", "callback_query"],
          drop_pending_updates: false
        });
        return json({ ok: true, webhook_registered: result, message: "Webhook registered successfully" });
      } catch (error) {
        console.error("Webhook setup failed:", error?.message || "Unknown error");
        return json({ ok: false, error: "Telegram rejected webhook setup. Check bot token and webhook URL." }, 502);
      }
    }

    if (request.method !== "POST" || url.pathname !== "/telegram/webhook") {
      return json({ error: "Not found" }, 404);
    }

    if (!env.TELEGRAM_WEBHOOK_SECRET || !env.TELEGRAM_BOT_TOKEN || !env.DB) {
      return json({ error: "Worker secrets or D1 binding are not configured" }, 503);
    }

    const suppliedSecret = request.headers.get("X-Telegram-Bot-Api-Secret-Token") || "";
    if (!safeEqual(suppliedSecret, env.TELEGRAM_WEBHOOK_SECRET)) {
      return json({ error: "Unauthorized" }, 401);
    }

    let update;
    try {
      update = await request.json();
    } catch {
      return json({ error: "Invalid JSON" }, 400);
    }

    if (!Number.isSafeInteger(update?.update_id) || update.update_id < 0) {
      return json({ error: "Missing or invalid Telegram update_id" }, 400);
    }

    let claimed = false;
    try {
      claimed = await claimUpdate(env.DB, update.update_id);
      if (!claimed) return json({ ok: true, duplicate: true });

      await handleUpdate(env, update);

      await env.DB.prepare(
        "UPDATE hs_processed_updates SET status = 'processed', processed_at = CURRENT_TIMESTAMP WHERE update_id = ?",
      ).bind(update.update_id).run();

      return json({ ok: true });
    } catch (error) {
      console.error("Webhook update failed:", error?.message || "Unknown error");
      await logLegacyError(env.DB,"telegram_webhook",error);
      if (claimed) {
        try {
          await env.DB.prepare(
            "UPDATE hs_processed_updates SET status = 'failed' WHERE update_id = ?",
          ).bind(update.update_id).run();
        } catch (markError) {
          console.error("Could not mark Telegram update as failed:", markError?.message || "Unknown error");
        }
      }
      // A 5xx response asks Telegram to retry the update instead of silently dropping it.
      return json({ ok: false, error: "Update processing failed" }, 500);
    }
  },
};

export { normalizeDigits, parseLegacyTaskInput, validTaskDue, taskFilterSql, parseReminderOffset, zonedWallNow, reminderWallTime, pdfOperationDetails, runILoveApiFiles, buildTaskRichMessage, createDocxFromText, extractDocxText, validateLegacyAdminSetting, parseWatermarkInput, uaseStagingBase };
