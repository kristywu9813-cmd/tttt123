"""
AI Execution Companion OS v3 — Telegram Bot
=============================================
核心：用户只说目标+期限 → AI自动拆解 → 每天一键开始
用户永远不需要自己创建任务、选择任务、做任何决策。
"""

import os
import re
import json
import sqlite3
import logging
from datetime import datetime, date
from typing import Optional

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler,
    MessageHandler, ContextTypes, filters,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

DB_PATH = os.environ.get("ECOS_DB_PATH", "ecos.db")

def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn

def init_db():
    conn = get_conn()
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY, streak_days INTEGER DEFAULT 0,
        last_progress_date TEXT, low_energy_mode INTEGER DEFAULT 0,
        created_at TEXT DEFAULT (datetime('now')));
    CREATE TABLE IF NOT EXISTS goals (
        goal_id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
        title TEXT NOT NULL, deadline TEXT, is_active INTEGER DEFAULT 1,
        created_at TEXT DEFAULT (datetime('now')));
    CREATE TABLE IF NOT EXISTS tasks (
        task_id INTEGER PRIMARY KEY AUTOINCREMENT, goal_id INTEGER NOT NULL,
        title TEXT NOT NULL, description TEXT, order_num INTEGER DEFAULT 0,
        status TEXT DEFAULT 'not_started', created_at TEXT DEFAULT (datetime('now')));
    CREATE TABLE IF NOT EXISTS mainlines (
        mainline_id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
        task_id INTEGER, date TEXT NOT NULL, title TEXT NOT NULL,
        created_at TEXT DEFAULT (datetime('now')));
    CREATE TABLE IF NOT EXISTS steps (
        step_id INTEGER PRIMARY KEY AUTOINCREMENT, mainline_id INTEGER NOT NULL,
        kind TEXT DEFAULT 'micro', duration_min INTEGER DEFAULT 2,
        instruction TEXT NOT NULL, acceptance_criteria TEXT NOT NULL,
        status TEXT DEFAULT 'ready', created_at TEXT DEFAULT (datetime('now')));
    CREATE TABLE IF NOT EXISTS deferred_links (
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
        step_id INTEGER NOT NULL, mainline_id INTEGER,
        created_at TEXT DEFAULT (datetime('now')));
    CREATE TABLE IF NOT EXISTS stuck_events (
        event_id INTEGER PRIMARY KEY AUTOINCREMENT, step_id INTEGER NOT NULL,
        stuck_type TEXT NOT NULL, emotion TEXT,
        timestamp TEXT DEFAULT (datetime('now')));
    CREATE TABLE IF NOT EXISTS evidence (
        evidence_id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
        text TEXT NOT NULL, tags TEXT DEFAULT '["small_win"]',
        timestamp TEXT DEFAULT (datetime('now')));
    """)
    conn.commit(); conn.close()

def ensure_user(uid):
    conn = get_conn()
    r = conn.execute("SELECT * FROM users WHERE user_id=?", (uid,)).fetchone()
    if not r:
        conn.execute("INSERT INTO users (user_id) VALUES (?)", (uid,))
        conn.commit()
        r = conn.execute("SELECT * FROM users WHERE user_id=?", (uid,)).fetchone()
    conn.close(); return dict(r)

def get_user(uid):
    conn = get_conn()
    r = conn.execute("SELECT * FROM users WHERE user_id=?", (uid,)).fetchone()
    conn.close(); return dict(r) if r else None

def update_user(uid, **kw):
    conn = get_conn()
    conn.execute(f"UPDATE users SET {','.join(f'{k}=?' for k in kw)} WHERE user_id=?", list(kw.values())+[uid])
    conn.commit(); conn.close()

def update_streak(uid):
    u = get_user(uid); today = date.today().isoformat()
    if u["last_progress_date"] != today:
        n = u["streak_days"]+1; update_user(uid, streak_days=n, last_progress_date=today); return n
    return u["streak_days"]

def create_goal(uid, title, deadline=None):
    conn = get_conn()
    conn.execute("UPDATE goals SET is_active=0 WHERE user_id=?", (uid,))
    cur = conn.execute("INSERT INTO goals (user_id,title,deadline) VALUES (?,?,?)", (uid,title,deadline))
    gid = cur.lastrowid; conn.commit(); conn.close(); return gid

def get_active_goal(uid):
    conn = get_conn()
    r = conn.execute("SELECT * FROM goals WHERE user_id=? AND is_active=1 ORDER BY created_at DESC LIMIT 1",(uid,)).fetchone()
    conn.close(); return dict(r) if r else None

def create_task(goal_id, title, desc="", order=0):
    conn = get_conn()
    cur = conn.execute("INSERT INTO tasks (goal_id,title,description,order_num) VALUES (?,?,?,?)",(goal_id,title,desc,order))
    tid = cur.lastrowid; conn.commit(); conn.close(); return tid

def get_next_task(goal_id):
    conn = get_conn()
    r = conn.execute("SELECT * FROM tasks WHERE goal_id=? AND status='in_progress' ORDER BY order_num LIMIT 1",(goal_id,)).fetchone()
    if not r: r = conn.execute("SELECT * FROM tasks WHERE goal_id=? AND status='not_started' ORDER BY order_num LIMIT 1",(goal_id,)).fetchone()
    conn.close(); return dict(r) if r else None

def get_alt_task(goal_id, exclude_id):
    conn = get_conn()
    r = conn.execute("SELECT * FROM tasks WHERE goal_id=? AND status IN ('not_started','in_progress') AND task_id!=? ORDER BY order_num LIMIT 1",(goal_id,exclude_id)).fetchone()
    conn.close(); return dict(r) if r else None

def list_all_tasks(goal_id):
    conn = get_conn()
    rows = conn.execute("SELECT * FROM tasks WHERE goal_id=? ORDER BY order_num",(goal_id,)).fetchall()
    conn.close(); return [dict(r) for r in rows]

def update_task(tid, **kw):
    conn = get_conn()
    conn.execute(f"UPDATE tasks SET {','.join(f'{k}=?' for k in kw)} WHERE task_id=?", list(kw.values())+[tid])
    conn.commit(); conn.close()

def count_tasks(goal_id):
    conn = get_conn()
    t = conn.execute("SELECT COUNT(*) FROM tasks WHERE goal_id=?",(goal_id,)).fetchone()[0]
    d = conn.execute("SELECT COUNT(*) FROM tasks WHERE goal_id=? AND status='completed'",(goal_id,)).fetchone()[0]
    conn.close(); return t, d

def create_mainline(uid, title, task_id=None):
    conn = get_conn()
    cur = conn.execute("INSERT INTO mainlines (user_id,task_id,date,title) VALUES (?,?,?,?)",(uid,task_id,date.today().isoformat(),title))
    mid = cur.lastrowid; conn.commit(); conn.close(); return mid

def get_today_mainline(uid):
    conn = get_conn()
    r = conn.execute("SELECT * FROM mainlines WHERE user_id=? AND date=? ORDER BY created_at DESC LIMIT 1",(uid,date.today().isoformat())).fetchone()
    conn.close(); return dict(r) if r else None

def create_step(ml_id, kind, dur, instruction, criteria):
    conn = get_conn()
    cur = conn.execute("INSERT INTO steps (mainline_id,kind,duration_min,instruction,acceptance_criteria) VALUES (?,?,?,?,?)",(ml_id,kind,dur,instruction,criteria))
    sid = cur.lastrowid; conn.commit(); conn.close(); return sid

def get_step(sid):
    conn = get_conn()
    r = conn.execute("SELECT * FROM steps WHERE step_id=?",(sid,)).fetchone()
    conn.close(); return dict(r) if r else None

def update_step(sid, **kw):
    conn = get_conn()
    conn.execute(f"UPDATE steps SET {','.join(f'{k}=?' for k in kw)} WHERE step_id=?", list(kw.values())+[sid])
    conn.commit(); conn.close()

def get_active_step(ml_id):
    conn = get_conn()
    r = conn.execute("SELECT * FROM steps WHERE mainline_id=? AND status IN ('ready','executing') ORDER BY created_at DESC LIMIT 1",(ml_id,)).fetchone()
    conn.close(); return dict(r) if r else None

def create_deferred(uid, step_id, ml_id):
    conn = get_conn()
    conn.execute("INSERT INTO deferred_links (user_id,step_id,mainline_id) VALUES (?,?,?)",(uid,step_id,ml_id))
    conn.commit(); conn.close()

def get_deferred(uid):
    conn = get_conn()
    r = conn.execute("SELECT dl.*,s.instruction,s.acceptance_criteria,s.duration_min,m.title as ml_title FROM deferred_links dl JOIN steps s ON dl.step_id=s.step_id JOIN mainlines m ON dl.mainline_id=m.mainline_id WHERE dl.user_id=? ORDER BY dl.created_at DESC LIMIT 1",(uid,)).fetchone()
    conn.close(); return dict(r) if r else None

def clear_deferred(uid):
    conn = get_conn()
    conn.execute("DELETE FROM deferred_links WHERE user_id=?",(uid,))
    conn.commit(); conn.close()

def create_evidence(uid, text, tags=None):
    conn = get_conn()
    conn.execute("INSERT INTO evidence (user_id,text,tags) VALUES (?,?,?)",(uid,text,json.dumps(tags or ["small_win"])))
    conn.commit(); conn.close()

def list_evidence(uid, limit=10):
    conn = get_conn()
    rows = conn.execute("SELECT * FROM evidence WHERE user_id=? ORDER BY timestamp DESC LIMIT ?",(uid,limit)).fetchall()
    conn.close(); return [dict(r) for r in rows]

def create_stuck_event(sid, st, emo=None):
    conn = get_conn()
    conn.execute("INSERT INTO stuck_events (step_id,stuck_type,emotion) VALUES (?,?,?)",(sid,st,emo))
    conn.commit(); conn.close()

# ═══════════════════════════════════════════
# LLM
# ═══════════════════════════════════════════
_oai = None
def _get_oai():
    global _oai
    if _oai is None:
        k = os.environ.get("OPENAI_API_KEY","").strip()
        if not k: return None
        try:
            from openai import OpenAI; _oai = OpenAI(api_key=k)
        except: return None
    return _oai

def _llm(sys, msg, retries=1, mt=1500):
    c = _get_oai()
    if not c: return None
    for i in range(retries+1):
        try:
            x = "\n⚠️只输出JSON。" if i>0 else ""
            r = c.chat.completions.create(model=os.environ.get("OPENAI_MODEL","gpt-4o-mini"),
                messages=[{"role":"system","content":sys+x},{"role":"user","content":msg}],
                temperature=0.7,max_tokens=mt,response_format={"type":"json_object"})
            return json.loads(r.choices[0].message.content.strip())
        except Exception as e: logger.warning(f"LLM err {i+1}: {e}")
    return None

S = """你是"执行陪伴系统"的AI引擎。只输出JSON。语气：坚定温和短句。中文。"""

def llm_gen_tasks(goal, deadline=None):
    sys = S+"""把目标拆解成10-20个具体可执行的小任务，按最优执行顺序排列。
每个任务1-3小时可完成。前3个特别简单帮用户建立信心。
输出：{"type":"task_list","tasks":[{"title":"<20字","description":"<40字，做什么怎么算完成"}]}"""
    u = f"目标：{goal}"
    if deadline: u += f"\n期限：{deadline}"
    r = _llm(sys, u, mt=2000)
    if r and "tasks" in r: return r["tasks"]
    return [{"title":"明确第一步","description":"写下最具体的第一个动作"},
            {"title":"完成最小交付","description":"做出最简版本"},
            {"title":"回顾规划","description":"检查进度确定下一步"}]

def llm_micro(task, desc=None, ctx=None):
    sys = S+'\n输出：{"type":"micro_step","micro_step":{"duration_min":2,"instruction":"2分钟内可完成的具体动作","acceptance_criteria":"完成标准"}}'
    u = f"任务：{task}"
    if desc: u += f"\n描述：{desc}"
    if ctx: u += f"\n{ctx}"
    r = _llm(sys, u)
    if r and "micro_step" in r: return r
    return {"type":"micro_step","micro_step":{"duration_min":2,"instruction":f"打开「{task[:15]}」相关材料","acceptance_criteria":"材料已打开"}}

def llm_upgrade(task, micro_instr=None):
    sys = S+'\n输出：{"type":"next_step","step":{"duration_min":8,"instruction":"8分钟深入动作","acceptance_criteria":"完成标准"}}'
    u = f"任务：{task}"
    if micro_instr: u += f"\n刚完成：{micro_instr}"
    r = _llm(sys, u)
    if r and "step" in r: return r
    return {"type":"next_step","step":{"duration_min":8,"instruction":f"继续「{task[:15]}」","acceptance_criteria":"能说出完成了什么"}}

def llm_intervention(st, emo=None, task=None, ev_list=None):
    evs = ""
    if st == "SELF_LIMITING" and ev_list:
        evs = f"\n必须包含evidence_quotes数组：{json.dumps(ev_list[:5],ensure_ascii=False)}"
    sys = S+f'\n输出：{{"type":"intervention","stuck_type":"{st}","body_reset":"30秒身体动作","intervention_text":"<100字干预","restart_step":{{"duration_min":2,"instruction":"...","acceptance_criteria":"..."}},"push_line":"一句话","evidence_quotes":null}}{evs}'
    u = f"卡点：{st}"
    if emo: u += f"\n情绪：{emo}"
    if task: u += f"\n任务：{task}"
    r = _llm(sys, u)
    if r and "intervention_text" in r:
        if st=="SELF_LIMITING" and not r.get("evidence_quotes") and ev_list: r["evidence_quotes"]=ev_list[:3]
        return r
    FB={"PERFECTIONISM":("握拳3秒松开。","完美是陷阱。做烂版本。",{"duration_min":2,"instruction":"写3个词不准改","acceptance_criteria":"3个词出现了"},"烂版本>空白→"),
        "GOAL_TOO_BIG":("站起来伸展5秒。","只看下一步。",{"duration_min":2,"instruction":"只打开文件","acceptance_criteria":"文件打开了"},"打开=开始→"),
        "OVERTHINKING":("深呼吸两轮。","开始了才想清楚。",{"duration_min":2,"instruction":"直接做第一个动作","acceptance_criteria":"动手了"},"动了就对了→"),
        "EMOTIONAL_FRICTION":("踩实地面10秒。","给情绪取名带着它做。",{"duration_min":2,"instruction":"写下任务标题","acceptance_criteria":"写了"},"在动了→"),
        "REWARD_MISMATCH":("手机推远。","2分钟后带完成感再刷。",{"duration_min":2,"instruction":"手机远离打开材料","acceptance_criteria":"材料打开了"},"2分钟后自由→"),
        "SELF_LIMITING":("手按桌面5秒松开。","不行是想法不是事实。",{"duration_min":2,"instruction":"写：我可以试2分钟","acceptance_criteria":"写了"},"试了=证据→")}
    fb=FB.get(st,FB["OVERTHINKING"])
    return {"type":"intervention","stuck_type":st,"body_reset":fb[0],"intervention_text":fb[1],"restart_step":fb[2],"push_line":fb[3],
            "evidence_quotes":ev_list[:3] if st=="SELF_LIMITING" and ev_list else None}

# ═══════════════════════════════════════════
# BOT HANDLERS
# ═══════════════════════════════════════════
def bkb(b):
    return InlineKeyboardMarkup([[InlineKeyboardButton(text=t,callback_data=d) for t,d in row] for row in b])

async def _send(msg, text, mk=None):
    try: await msg.edit_text(text, parse_mode="HTML", reply_markup=mk)
    except: await msg.reply_text(text, parse_mode="HTML", reply_markup=mk)

async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id; ensure_user(uid)
    goal = get_active_goal(uid)
    if goal:
        t,d = count_tasks(goal["goal_id"])
        await update.message.reply_text(
            f"🎯 <b>{goal['title']}</b>\n📊 {d}/{t} 完成\n\n准备好了吗？",
            parse_mode="HTML", reply_markup=bkb([
                [("▶️ 开始今天", "cmd_today")],[("📊 进度", "show_progress")],[("🔄 新目标", "new_goal")]]))
    else:
        await update.message.reply_text(
            "🎯 <b>Execution Companion</b>\n\n告诉我你的目标，我帮你拆解。\n你只需要按「开始」。",
            parse_mode="HTML", reply_markup=bkb([[("🎯 设置目标", "new_goal")]]))

async def _ask_goal(msg, ctx):
    ctx.user_data["awaiting"] = "goal"
    await _send(msg, "🎯 <b>你的目标是什么？</b>\n\n一句话，例如：\n· <i>拿到WGU计算机学位</i>\n· <i>30天发10条视频</i>\n· <i>做出MVP产品</i>\n\n直接发消息 👇")

async def _ask_deadline(msg, ctx, title):
    ctx.user_data["goal_title"] = title; ctx.user_data["awaiting"] = "deadline"
    await _send(msg, f"🎯 <b>{title}</b>\n\n⏰ 打算多久完成？",
        bkb([[("2周","dl_2周"),("1个月","dl_1个月")],[("3个月","dl_3个月"),("6个月","dl_6个月")],[("先开始再说","dl_none")]]))

async def _gen_tasks(msg, ctx, uid, title, deadline):
    await _send(msg, "⏳ <b>AI 正在拆解任务…</b>（约10秒）")
    gid = create_goal(uid, title, deadline)
    tasks = llm_gen_tasks(title, deadline)
    for i,t in enumerate(tasks): create_task(gid, t.get("title",f"任务{i+1}"), t.get("description",""), i)
    n = len(tasks)
    lines = [f"✅ <b>搞定！</b>\n",f"🎯 {title}",f"⏰ {deadline or '灵活'}",f"📋 <b>{n}</b> 个任务已生成\n"]
    for i,t in enumerate(tasks[:5]): lines.append(f"  {i+1}. {t.get('title','')}")
    if n>5: lines.append(f"  … 还有{n-5}个")
    lines.append("\n<b>现在开始第一步？</b>")
    await _send(msg, "\n".join(lines), bkb([[("▶️ 开始！","cmd_today")],[("📋 全部任务","show_progress")]]))

async def cmd_today(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    msg = update.message or update.callback_query.message
    uid = update.effective_user.id; ensure_user(uid)
    if update.callback_query: await update.callback_query.answer()
    goal = get_active_goal(uid)
    if not goal: return await _ask_goal(msg, ctx)
    # deferred
    df = get_deferred(uid)
    if df:
        ctx.user_data["step_id"]=df["step_id"]; ctx.user_data["ml_id"]=df["mainline_id"]
        update_step(df["step_id"],status="ready"); clear_deferred(uid)
        await _send(msg, f"📌 <b>继续上次</b>\n\n🔹 {df['ml_title']}\n\n{df['instruction']}\n\n✅ {df['acceptance_criteria']}",
            bkb([[("▶️ 开始 2 分钟","timer_micro")]]))
        return
    # existing today
    ex = get_today_mainline(uid)
    if ex:
        step = get_active_step(ex["mainline_id"])
        if step:
            ctx.user_data["step_id"]=step["step_id"]; ctx.user_data["ml_id"]=ex["mainline_id"]
            tc = "timer_micro" if step["kind"]=="micro" else "timer_upgrade"
            await _send(msg, f"📌 <b>{ex['title']}</b>\n\n{step['instruction']}\n\n✅ {step['acceptance_criteria']}",
                bkb([[("▶️ 开始 {0} 分钟".format(step['duration_min']),tc)]]))
            return
    # auto pick
    task = get_next_task(goal["goal_id"])
    if not task:
        t,d = count_tasks(goal["goal_id"])
        await _send(msg, f"🎉 <b>全部完成！</b>\n\n🎯 {goal['title']}\n📊 {d}/{t} ✅",
            bkb([[("🎯 新目标","new_goal")]]))
        return
    update_task(task["task_id"],status="in_progress")
    ml_id = create_mainline(uid, task["title"], task["task_id"])
    ctx.user_data["ml_id"]=ml_id; ctx.user_data["task_id"]=task["task_id"]
    micro = llm_micro(task["title"], task.get("description"))
    ms = micro["micro_step"]
    sid = create_step(ml_id,"micro",ms["duration_min"],ms["instruction"],ms["acceptance_criteria"])
    ctx.user_data["step_id"]=sid
    t,d = count_tasks(goal["goal_id"])
    await _send(msg,
        f"📌 <b>今日任务</b>：{task['title']}\n📊 {d}/{t}\n\n🔹 <b>2 分钟起步</b>\n\n{ms['instruction']}\n\n✅ {ms['acceptance_criteria']}",
        bkb([[("▶️ 开始 2 分钟","timer_micro")],[("🔄 换一个","switch_task"),("🔋 低能量","low_energy")]]))

async def cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query; await q.answer()
    d = q.data; uid = update.effective_user.id; ensure_user(uid)

    if d=="cmd_today": return await cmd_today(update, ctx)
    if d=="cmd_start": return await cmd_start(update, ctx)
    if d=="new_goal": return await _ask_goal(q.message, ctx)

    if d.startswith("dl_"):
        dl = d[3:]; dl = None if dl=="none" else dl
        title = ctx.user_data.get("goal_title","目标"); ctx.user_data["awaiting"]=None
        return await _gen_tasks(q.message, ctx, uid, title, dl)

    if d=="switch_task":
        goal=get_active_goal(uid)
        if not goal: return
        cur=ctx.user_data.get("task_id"); alt=get_alt_task(goal["goal_id"],cur) if cur else get_next_task(goal["goal_id"])
        if not alt:
            await q.edit_message_text("没有其他任务了。",reply_markup=bkb([[("▶️ 开始","timer_micro")]])); return
        update_task(alt["task_id"],status="in_progress")
        ml_id=ctx.user_data.get("ml_id")
        if ml_id:
            cn=get_conn(); cn.execute("UPDATE mainlines SET title=?,task_id=? WHERE mainline_id=?",(alt["title"],alt["task_id"],ml_id)); cn.commit(); cn.close()
        ctx.user_data["task_id"]=alt["task_id"]
        micro=llm_micro(alt["title"],alt.get("description")); ms=micro["micro_step"]
        sid=create_step(ml_id,"micro",ms["duration_min"],ms["instruction"],ms["acceptance_criteria"])
        ctx.user_data["step_id"]=sid
        await q.edit_message_text(f"📌 <b>切换</b>：{alt['title']}\n\n{ms['instruction']}\n\n✅ {ms['acceptance_criteria']}",
            parse_mode="HTML",reply_markup=bkb([[("▶️ 开始 2 分钟","timer_micro")]]))
        return

    if d=="low_energy":
        goal=get_active_goal(uid)
        if not goal: return
        task=get_next_task(goal["goal_id"])
        if not task: return
        ml_id=ctx.user_data.get("ml_id")
        micro=llm_micro(task["title"],task.get("description"),"用户能量极低，给最简单的动作，比如只打开文件或写一个词")
        ms=micro["micro_step"]; sid=create_step(ml_id,"micro",ms["duration_min"],ms["instruction"],ms["acceptance_criteria"])
        ctx.user_data["step_id"]=sid
        await q.edit_message_text(f"🔋 <b>低能量</b>\n\n{ms['instruction']}\n\n✅ {ms['acceptance_criteria']}",
            parse_mode="HTML",reply_markup=bkb([[("▶️ 开始 2 分钟","timer_micro")]]))
        return

    if d=="timer_micro":
        sid=ctx.user_data.get("step_id")
        if sid: update_step(sid,status="executing")
        await q.edit_message_text("⏱ <b>2 分钟开始！</b>\n\n做完点完成。",parse_mode="HTML",
            reply_markup=bkb([[("✅ 完成了","done_micro")],[("🧱 卡住","stuck"),("↩️ 缩小","shrink")],[("🚪 退出","exit")]]))
        return

    if d=="timer_upgrade":
        sid=ctx.user_data.get("step_id")
        if sid: update_step(sid,status="executing")
        await q.edit_message_text("⏱ <b>8 分钟继续！</b>",parse_mode="HTML",
            reply_markup=bkb([[("✅ 完成了","done_upgrade")],[("🧱 卡住","stuck"),("↩️ 缩小","shrink")],[("🚪 退出","exit")]]))
        return

    if d=="done_micro":
        sid=ctx.user_data.get("step_id")
        if sid: update_step(sid,status="done")
        tid=ctx.user_data.get("task_id"); title="任务"
        if tid:
            cn=get_conn(); r=cn.execute("SELECT title FROM tasks WHERE task_id=?",(tid,)).fetchone(); cn.close()
            if r: title=r["title"]
        step=get_step(sid) if sid else None
        up=llm_upgrade(title,step["instruction"] if step else None); us=up["step"]
        ml_id=ctx.user_data.get("ml_id")
        ns=create_step(ml_id,"upgrade",us["duration_min"],us["instruction"],us["acceptance_criteria"])
        ctx.user_data["step_id"]=ns
        await q.edit_message_text(
            f"✅ <b>2 分钟完成！</b>\n\n🔥 继续 8 分钟？\n\n{us['instruction']}\n\n✅ {us['acceptance_criteria']}\n\n<i>结束也算赢。</i>",
            parse_mode="HTML",reply_markup=bkb([[("🔥 继续 8 分钟","timer_upgrade")],[("🌙 结束也算赢","review_start")]]))
        return

    if d=="done_upgrade":
        sid=ctx.user_data.get("step_id")
        if sid: update_step(sid,status="done")
        return await _review(q,ctx,uid)

    if d=="review_start": return await _review(q,ctx,uid)

    if d=="stuck":
        await q.edit_message_text("先给情绪取名：",reply_markup=bkb([
            [("😤 烦躁","emo_烦躁"),("😰 焦虑","emo_焦虑")],[("😩 疲惫","emo_疲惫"),("😔 沮丧","emo_沮丧")],[("🤷 说不清","emo_说不清")]]))
        return

    if d.startswith("emo_"):
        ctx.user_data["emo"]=d[4:]
        await q.edit_message_text(f"情绪：<b>{d[4:]}</b>\n\n什么卡住了？",parse_mode="HTML",
            reply_markup=bkb([[("✨ 完美主义","st_PERFECTIONISM"),("🏔 太大","st_GOAL_TOO_BIG")],
                [("🌀 想太多","st_OVERTHINKING"),("😶‍🌫️ 情绪","st_EMOTIONAL_FRICTION")],
                [("📱 刷手机","st_REWARD_MISMATCH"),("🔒 不行","st_SELF_LIMITING")]]))
        return

    if d.startswith("st_"):
        st=d[3:]; emo=ctx.user_data.get("emo",""); sid=ctx.user_data.get("step_id"); tid=ctx.user_data.get("task_id"); ml_id=ctx.user_data.get("ml_id")
        tt=None
        if tid:
            cn=get_conn(); r=cn.execute("SELECT title FROM tasks WHERE task_id=?",(tid,)).fetchone(); cn.close()
            if r: tt=r["title"]
        ev_list=None
        if st=="SELF_LIMITING":
            evs=list_evidence(uid,5); ev_list=[e["text"] for e in evs] if evs else None
        if sid: create_stuck_event(sid,st,emo)
        iv=llm_intervention(st,emo,tt,ev_list)
        lines=[f"💬 <b>{iv.get('intervention_text','')}</b>\n",f"🫁 <i>{iv.get('body_reset','')}</i>\n"]
        if iv.get("evidence_quotes"):
            lines.append("📋 <b>证据：</b>")
            for eq in iv["evidence_quotes"]: lines.append(f"  · {eq[:60]}")
            lines.append("")
        rs=iv.get("restart_step",{})
        lines+=[f"🔸 <b>{rs.get('duration_min',2)}分钟起步</b>\n",rs.get("instruction",""),f"\n✅ {rs.get('acceptance_criteria','')}",f"\n💬 <i>{iv.get('push_line','→')}</i>"]
        if ml_id:
            ns=create_step(ml_id,"micro",rs.get("duration_min",2),rs.get("instruction","做最小动作"),rs.get("acceptance_criteria","动了"))
            ctx.user_data["step_id"]=ns
        await q.edit_message_text("\n".join(lines),parse_mode="HTML",reply_markup=bkb([[("▶️ 开始 2 分钟","timer_micro")]]))
        return

    if d=="shrink":
        sid=ctx.user_data.get("step_id"); ml_id=ctx.user_data.get("ml_id")
        step=get_step(sid) if sid else None; instr=step["instruction"] if step else "做动作"
        first=instr.split("，")[0] if "，" in instr else instr.split("。")[0]
        if ml_id: ns=create_step(ml_id,"micro",2,f"只做：{first}","做完了"); ctx.user_data["step_id"]=ns
        await q.edit_message_text(f"↩️ <b>缩小</b>\n\n只做：{first}\n\n✅ 做完=赢",parse_mode="HTML",
            reply_markup=bkb([[("▶️ 开始 2 分钟","timer_micro")]]))
        return

    if d=="exit":
        sid=ctx.user_data.get("step_id"); ml_id=ctx.user_data.get("ml_id")
        if sid and ml_id: update_step(sid,status="deferred"); create_deferred(uid,sid,ml_id)
        await q.edit_message_text("🌙 <b>明天继续。</b>退出≠失败。",parse_mode="HTML")
        return

    if d=="task_done_yes":
        tid=ctx.user_data.get("task_id")
        if tid: update_task(tid,status="completed")
        return await _finish_review(q,ctx,uid,True)
    if d=="task_done_no": return await _finish_review(q,ctx,uid,False)

    if d=="session_end":
        u=get_user(uid); goal=get_active_goal(uid)
        lines=["🌙 <b>完成了</b>\n",f"🔥 连续 <b>{u['streak_days']}</b> 天"]
        if goal: t,dn=count_tasks(goal["goal_id"]); lines.append(f"📊 {dn}/{t}")
        lines.append("\n明天见。")
        await q.edit_message_text("\n".join(lines),parse_mode="HTML",reply_markup=bkb([[("🎯 继续","cmd_today")]]))
        return

    if d=="show_progress": return await _progress(q,uid)

    if d.startswith("tg_"):
        tid=int(d[3:]); cn=get_conn(); r=cn.execute("SELECT status FROM tasks WHERE task_id=?",(tid,)).fetchone(); cn.close()
        if r:
            cy={"not_started":"in_progress","in_progress":"completed","completed":"not_started"}
            update_task(tid,status=cy.get(r["status"],"not_started"))
        return await _progress(q,uid)

async def _review(q,ctx,uid):
    tid=ctx.user_data.get("task_id"); task=None
    if tid:
        cn=get_conn(); r=cn.execute("SELECT * FROM tasks WHERE task_id=?",(tid,)).fetchone(); cn.close()
        task=dict(r) if r else None
    if task:
        await q.edit_message_text(f"✅ <b>推进了一步！</b>\n\n「{task['title']}」完成了吗？",parse_mode="HTML",
            reply_markup=bkb([[("✅ 完成！下一个","task_done_yes")],[("还没完，下次继续","task_done_no")]]))
    else: await _finish_review(q,ctx,uid,False)

async def _finish_review(q,ctx,uid,done=False):
    tid=ctx.user_data.get("task_id"); sid=ctx.user_data.get("step_id"); step=get_step(sid) if sid else None
    tt="任务"
    if tid:
        cn=get_conn(); r=cn.execute("SELECT title FROM tasks WHERE task_id=?",(tid,)).fetchone(); cn.close()
        if r: tt=r["title"]
    ev=f"✅完成：{tt}" if done else f"推进了：{tt}"
    if step: ev+=f" → {step['instruction'][:30]}…"
    create_evidence(uid,ev,["small_win"]+(["task_complete"] if done else []))
    streak=update_streak(uid); goal=get_active_goal(uid)
    prog=""
    if goal: t,d=count_tasks(goal["goal_id"]); prog=f"\n📊 {d}/{t}"
    await q.edit_message_text(
        f"📋 <b>记录了</b>\n\n「{ev}」\n\n🔥 连续 <b>{streak}</b> 天{prog}\n\n每一步=证据。",
        parse_mode="HTML",reply_markup=bkb([[("🎯 下一步","cmd_today")],[("🌙 结束","session_end")]]))

async def _progress(q,uid):
    goal=get_active_goal(uid)
    if not goal: await q.edit_message_text("没有目标。",reply_markup=bkb([[("🎯 设置","new_goal")]])); return
    tasks=list_all_tasks(goal["goal_id"]); t,d=count_tasks(goal["goal_id"])
    ic={"not_started":"⬜","in_progress":"🟡","completed":"✅"}
    lines=[f"🎯 <b>{goal['title']}</b>",f"📊 {d}/{t}\n"]
    for tk in tasks: lines.append(f"{ic.get(tk['status'],'⬜')} {tk['title']}")
    btns=[[("▶️ 开始","cmd_today")],[("🔄 新目标","new_goal")]]
    await q.edit_message_text("\n".join(lines),parse_mode="HTML",reply_markup=bkb(btns))

async def handle_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid=update.effective_user.id; text=update.message.text.strip(); aw=ctx.user_data.get("awaiting"); ensure_user(uid)
    if aw=="goal": ctx.user_data["awaiting"]=None; return await _ask_deadline(update.message,ctx,text)
    if aw=="deadline": ctx.user_data["awaiting"]=None; return await _gen_tasks(update.message,ctx,uid,ctx.user_data.get("goal_title","目标"),text)
    goal=get_active_goal(uid)
    if not goal: return await _ask_deadline(update.message,ctx,text)
    await update.message.reply_text("👇",reply_markup=bkb([[("▶️ 开始今天","cmd_today")]]))

async def cmd_evidence(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid=update.effective_user.id; evs=list_evidence(uid,10)
    if not evs: await update.message.reply_text("📋 空的。发 /today 开始。"); return
    u=get_user(uid); lines=[f"📋 <b>证据库</b>\n"]
    for e in evs: lines.append(f"  · {e['text'][:60]}")
    lines.append(f"\n🔥 连续 <b>{u['streak_days']}</b> 天")
    await update.message.reply_text("\n".join(lines),parse_mode="HTML")

async def cmd_progress(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid=update.effective_user.id; goal=get_active_goal(uid)
    if not goal: await update.message.reply_text("没有目标。发 /start"); return
    tasks=list_all_tasks(goal["goal_id"]); t,d=count_tasks(goal["goal_id"])
    ic={"not_started":"⬜","in_progress":"🟡","completed":"✅"}
    lines=[f"🎯 <b>{goal['title']}</b>",f"📊 {d}/{t}\n"]
    for tk in tasks: lines.append(f"{ic.get(tk['status'],'⬜')} {tk['title']}")
    await update.message.reply_text("\n".join(lines),parse_mode="HTML")

def main():
    token=os.environ.get("TELEGRAM_BOT_TOKEN","").strip()
    if not token: print("ERROR: set TELEGRAM_BOT_TOKEN"); return
    init_db(); logger.info("DB ready")
    if os.environ.get("OPENAI_API_KEY","").strip(): logger.info("OpenAI ✓")
    else: logger.warning("No OPENAI_API_KEY → fallback")
    app=Application.builder().token(token).build()
    app.add_handler(CommandHandler("start",cmd_start))
    app.add_handler(CommandHandler("today",cmd_today))
    app.add_handler(CommandHandler("evidence",cmd_evidence))
    app.add_handler(CommandHandler("progress",cmd_progress))
    app.add_handler(CallbackQueryHandler(cb))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    logger.info("🚀 Execution Companion Bot v3 running...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__=="__main__": main()
