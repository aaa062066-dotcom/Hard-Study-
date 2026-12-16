# ==================================================
# 22H. HARD STUDY QUIZ ENGINE (LOCAL, NO AI API)
# ==================================================

QUIZ_TYPES = {"mcq": "اختيار من متعدد", "tf": "صح أو خطأ", "fill": "أكمل الفراغ"}


def _quiz_clear_chat_state(chat_id):
    runtime = quiz_runtime.pop(chat_id, None)
    if runtime:
        try:
            conn.execute("UPDATE quiz_attempts SET status='abandoned' WHERE id=? AND status='in_progress'", (runtime["attempt_id"],))
            conn.commit()
        except sqlite3.Error as error:
            print("Quiz abandon update error:", error)
    quiz_fill_mode.pop(chat_id, None)
    quiz_setup_state.pop(chat_id, None)
    quiz_admin_state.pop(chat_id, None)
    quiz_admin_scope.pop(chat_id, None)
    quiz_pdf_import_mode.pop(chat_id, None)
    quiz_ai_setup_state.pop(chat_id, None)


def _quiz_now():
    return datetime.now(AI_BAGHDAD_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _quiz_normalize_answer(value):
    value = (value or "").strip().casefold()
    value = re.sub(r"[\u064b-\u065f\u0670]", "", value)
    value = value.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
    value = re.sub(r"\s+", " ", value)
    return value.strip(" .،,؛;:!?؟")


def _quiz_parse_blocks(raw_text, forced_type=None):
    """Parse the documented plain-text question template. No answers are guessed."""
    source = (raw_text or "").replace("\r", "").strip()
    if not source:
        return [], ["النص فارغ."]
    blocks = re.split(r"(?m)^\s*(?:-{3,}|={3,})\s*$", source)
    parsed, errors = [], []
    for block_no, block in enumerate(blocks, 1):
        lines = [line.strip() for line in block.splitlines() if line.strip() and not re.match(r"^\[الصفحة\s+\d+\]$", line.strip())]
        if not lines:
            continue
        q_match = None
        q_line_index = None
        for line_index, line in enumerate(lines):
            q_match = re.match(r"^(?:Q(?:uestion)?\s*\d*|سؤال\s*\d*)\s*[:：]\s*(.+)$", line, re.I)
            if q_match:
                q_line_index = line_index
                break
        if not q_match:
            errors.append(f"الكتلة {block_no}: لم أجد سطراً يبدأ بـ Question: أو سؤال:")
            continue
        question_parts = [q_match.group(1).strip()]
        for continuation in lines[q_line_index + 1:]:
            if re.match(r"^(?:Type|النوع|Answer|Correct\s*Answer|الإجابة(?:\s*الصحيحة)?|الجواب|Explanation|التفسير|الشرح)\s*[:：]", continuation, re.I) or re.match(r"^[A-D]\s*[).:\-]", continuation, re.I):
                break
            question_parts.append(continuation)
        question_text = " ".join(question_parts).strip()
        type_value = forced_type
        for line in lines:
            m = re.match(r"^(?:Type|النوع)\s*[:：]\s*(.+)$", line, re.I)
            if m:
                token = m.group(1).strip().lower()
                type_value = "mcq" if token in ("mcq", "اختيار", "اختيار من متعدد") else "tf" if token in ("tf", "true/false", "صح وخطأ") else "fill" if token in ("fill", "blank", "اكمل", "أكمل الفراغ") else type_value
        options = []
        answer = ""
        explanation = ""
        for line in lines:
            om = re.match(r"^([A-D])\s*[).:\-]\s*(.+)$", line, re.I)
            if om:
                options.append((om.group(1).upper(), om.group(2).strip()))
                continue
            am = re.match(r"^(?:Answer|Correct\s*Answer|الإجابة(?:\s*الصحيحة)?|الجواب)\s*[:：]\s*(.+)$", line, re.I)
            if am:
                answer = am.group(1).strip()
                continue
            em = re.match(r"^(?:Explanation|التفسير|الشرح)\s*[:：]\s*(.*)$", line, re.I)
            if em:
                explanation = em.group(1).strip()
        qtype = type_value or ("mcq" if options else "fill")
        if qtype == "mcq":
            if len(options) < 2:
                errors.append(f"الكتلة {block_no}: سؤال الاختيار يحتاج خيارين على الأقل.")
                continue
            correct_letter = answer[:1].upper()
            correct_text = None
            if correct_letter in [x[0] for x in options]:
                correct_text = next(x[1] for x in options if x[0] == correct_letter)
            else:
                correct_text = next((x[1] for x in options if _quiz_normalize_answer(x[1]) == _quiz_normalize_answer(answer)), None)
            if not answer or not correct_text:
                errors.append(f"الكتلة {block_no}: الإجابة الصحيحة غير محددة أو لا تطابق الخيارات.")
                continue
            parsed.append({"type": "mcq", "question": question_text, "options": [{"text": t, "correct": t == correct_text} for _, t in options], "answers": [], "explanation": explanation})
        elif qtype == "tf":
            norm = _quiz_normalize_answer(answer)
            truth = {"صح", "صحيح", "true", "yes", "1"}
            falsehood = {"خطا", "خاطئ", "false", "no", "0"}
            if norm not in truth | falsehood:
                errors.append(f"الكتلة {block_no}: إجابة الصح والخطأ يجب أن تكون صح أو خطأ.")
                continue
            is_true = norm in truth
            parsed.append({"type": "tf", "question": question_text, "options": [{"text": "صح", "correct": is_true}, {"text": "خطأ", "correct": not is_true}], "answers": [], "explanation": explanation})
        elif qtype == "fill":
            answers = [x.strip() for x in re.split(r"[|;؛]", answer) if x.strip()]
            if not answers:
                errors.append(f"الكتلة {block_no}: أضف إجابة واحدة على الأقل بعد Answer:.")
                continue
            parsed.append({"type": "fill", "question": question_text, "options": [], "answers": answers, "explanation": explanation})
        else:
            errors.append(f"الكتلة {block_no}: نوع السؤال غير معروف.")
    return parsed, errors


def _quiz_legacy_required_quiz_id(subject):
    """
    Compatibility for older databases whose quiz_questions table still has a
    required quiz_id column. Current Hard Study Quiz does not use quiz containers.
    If a foreign key exists, reuse a real parent row; never fabricate a FK value.
    For a legacy non-FK column, reuse the existing legacy bucket or initialize it
    to 1. This does not alter or delete existing rows.
    """
    info = conn.execute("PRAGMA table_info(quiz_questions)").fetchall()
    column = next((row for row in info if row[1] == "quiz_id"), None)
    if not column:
        return None
    # PRAGMA table_info: cid, name, type, notnull, default, pk
    if not column[3] or column[4] is not None:
        return None

    foreign_keys = conn.execute("PRAGMA foreign_key_list(quiz_questions)").fetchall()
    fk = next((row for row in foreign_keys if row[3] == "quiz_id"), None)
    if fk:
        target_table, target_column = fk[2], fk[4]
        target_info = conn.execute(f'PRAGMA table_info("{target_table}")').fetchall()
        target_names = {row[1] for row in target_info}
        if target_column not in target_names:
            target_column = next((row[1] for row in target_info if row[5]), target_column)
        quoted_table = '"' + target_table.replace('"', '""') + '"'
        quoted_col = '"' + target_column.replace('"', '""') + '"'
        if "subject" in target_names:
            row = conn.execute(
                f"SELECT {quoted_col} FROM {quoted_table} WHERE subject=? ORDER BY {quoted_col} DESC LIMIT 1",
                (subject,)
            ).fetchone()
        else:
            row = conn.execute(
                f"SELECT {quoted_col} FROM {quoted_table} ORDER BY {quoted_col} DESC LIMIT 1"
            ).fetchone()
        if not row:
            raise sqlite3.IntegrityError(
                "الجدول القديم يتطلب quiz_id مرتبطاً بسجل أب، لكن لم يُعثر على سجل صالح في جدول الاختبارات."
            )
        return row[0]

    existing = conn.execute(
        "SELECT quiz_id FROM quiz_questions WHERE quiz_id IS NOT NULL ORDER BY quiz_id DESC LIMIT 1"
    ).fetchone()
    return existing[0] if existing else 1


def _quiz_question_column_values(subject, payload, created_by, file_row_id=None, include_quiz_id=True):
    """Build values for both current quiz tables and older denormalized schemas."""
    question = str(payload.get("question") or "")
    options = payload.get("options") or []
    option_texts = [str(item.get("text") or "") for item in options]
    correct_index = next(
        (index for index, item in enumerate(options) if item.get("correct")),
        None,
    )
    correct_letter = chr(65 + correct_index) if correct_index is not None else ""
    correct_text = option_texts[correct_index] if correct_index is not None else ""
    answers = [str(value) for value in (payload.get("answers") or []) if str(value).strip()]
    answer_text = " | ".join(answers) if answers else correct_text
    now = _quiz_now()

    values = {
        "subject": subject,
        "file_row_id": file_row_id,
        "question_type": payload.get("type", "mcq"),
        "type": payload.get("type", "mcq"),
        "question_text": question,
        "question": question,
        "text": question,
        "explanation": payload.get("explanation", ""),
        "points": payload.get("points", 1),
        "created_by": created_by,
        "created_at": now,
        "updated_at": now,
        "is_active": 1,
        "difficulty": payload.get("difficulty", "medium"),
        "source_page": payload.get("source_page"),
        "source_evidence": payload.get("source_evidence", ""),
        "generation_source": payload.get("generation_source", "manual"),
        "answer": answer_text,
        "answer_text": answer_text,
        "correct_answer": correct_text or answer_text,
        "correct_option": correct_letter,
        "correct_option_index": correct_index if correct_index is not None else 0,
        "correct_index": correct_index if correct_index is not None else 0,
        "answer_index": correct_index if correct_index is not None else 0,
        "options_json": json.dumps(option_texts, ensure_ascii=False),
    }

    for index in range(4):
        values[f"option{index + 1}"] = option_texts[index] if index < len(option_texts) else ""
        values[f"option_{index + 1}"] = option_texts[index] if index < len(option_texts) else ""
        values[f"option_{chr(97 + index)}"] = option_texts[index] if index < len(option_texts) else ""

    if include_quiz_id:
        legacy_quiz_id = _quiz_legacy_required_quiz_id(subject)
        if legacy_quiz_id is not None:
            values["quiz_id"] = legacy_quiz_id

    return values, correct_index


def _quiz_save_question(subject, payload, created_by, file_row_id=None, commit=True):
    table_info = conn.execute("PRAGMA table_info(quiz_questions)").fetchall()
    values, correct_index = _quiz_question_column_values(
        subject, payload, created_by, file_row_id
    )

    columns = []
    insert_values = []
    unsupported_required = []
    for column in table_info:
        name, declared_type = column[1], (column[2] or "").upper()
        not_null, default_value, is_primary_key = column[3], column[4], column[5]
        if name in values:
            value = values[name]
            if name == "correct_option" and ("INT" in declared_type or "REAL" in declared_type):
                value = (correct_index + 1) if correct_index is not None else 0
            columns.append(name)
            insert_values.append(value)
        elif is_primary_key:
            continue
        elif not_null and default_value is None:
            unsupported_required.append(name)

    if unsupported_required:
        raise sqlite3.IntegrityError(
            "Unsupported required legacy quiz_questions columns: "
            + ", ".join(unsupported_required)
        )

    quoted_columns = ",".join('"' + name.replace('"', '""') + '"' for name in columns)
    placeholders = ",".join("?" for _ in insert_values)
    cur = conn.execute(
        f"INSERT INTO quiz_questions({quoted_columns}) VALUES({placeholders})",
        insert_values,
    )
    question_id = cur.lastrowid

    for option in payload.get("options", []):
        conn.execute(
            "INSERT INTO quiz_options(question_id,option_text,is_correct) VALUES(?,?,?)",
            (question_id, option["text"], int(option["correct"])),
        )
    for answer in payload.get("answers", []):
        conn.execute(
            "INSERT INTO quiz_accepted_answers(question_id,answer_text) VALUES(?,?)",
            (question_id, answer),
        )
    if commit:
        conn.commit()
    return question_id


def _quiz_update_question(question_id, payload):
    try:
        conn.execute("BEGIN")
        current = conn.execute(
            "SELECT subject,file_row_id,created_by FROM quiz_questions WHERE id=?",
            (question_id,),
        ).fetchone()
        if not current:
            raise sqlite3.IntegrityError("Question not found.")
        subject, file_row_id, created_by = current
        values, correct_index = _quiz_question_column_values(
            subject, payload, created_by, file_row_id, include_quiz_id=False
        )
        table_info = conn.execute("PRAGMA table_info(quiz_questions)").fetchall()
        assignments, update_values = [], []
        for column in table_info:
            name, declared_type = column[1], (column[2] or "").upper()
            if name not in values or column[5]:
                continue
            value = values[name]
            if name == "correct_option" and ("INT" in declared_type or "REAL" in declared_type):
                value = (correct_index + 1) if correct_index is not None else 0
            assignments.append('"' + name.replace('"', '""') + '"=?')
            update_values.append(value)
        if assignments:
            conn.execute(
                "UPDATE quiz_questions SET " + ",".join(assignments) + " WHERE id=?",
                update_values + [question_id],
            )
        conn.execute("DELETE FROM quiz_options WHERE question_id=?", (question_id,))
        conn.execute("DELETE FROM quiz_accepted_answers WHERE question_id=?", (question_id,))
        for option in payload.get("options", []):
            conn.execute(
                "INSERT INTO quiz_options(question_id,option_text,is_correct) VALUES(?,?,?)",
                (question_id, option["text"], int(option["correct"])),
            )
        for answer in payload.get("answers", []):
            conn.execute(
                "INSERT INTO quiz_accepted_answers(question_id,answer_text) VALUES(?,?)",
                (question_id, answer),
            )
        conn.commit()
        return True
    except sqlite3.Error:
        conn.rollback()
        raise

def show_quiz_home(chat_id):
    current_screen[chat_id] = "quiz_home"
    keyboard = subjects_keyboard("quizsubject")
    keyboard.row(InlineKeyboardButton("📊 نتائجي", callback_data="quiz_my_results"), InlineKeyboardButton("🧠 مراجعة أخطائي", callback_data="quiz_review_errors"))
    keyboard.add(InlineKeyboardButton("🏆 المتصدرون", callback_data="quiz_leaderboard"))
    send_tracked(chat_id, "📝 Hard Study Quiz\n\nاختر المادة التي تريد التدرب عليها. جميع الاختبارات تدريبية، دون مؤقت، ويتم التصحيح محلياً.", keyboard)


def show_quiz_subject(chat_id, index):
    if not 0 <= index < len(SUBJECTS):
        return
    subject = SUBJECTS[index]
    total = conn.execute("SELECT COUNT(*) FROM quiz_questions WHERE subject=? AND is_active=1", (subject,)).fetchone()[0]
    keyboard = InlineKeyboardMarkup()
    if total:
        keyboard.add(InlineKeyboardButton(f"📚 جميع أسئلة المادة ({total})", callback_data=f"quiz_all:{index}"))
    files = conn.execute("""
        SELECT f.id, f.file_name,
               (SELECT COUNT(*) FROM quiz_questions q
                WHERE q.subject=f.subject AND q.is_active=1
                AND (q.file_row_id=f.id OR q.file_row_id IS NULL))
        FROM files f WHERE f.subject=? ORDER BY f.id
    """, (subject,)).fetchall()
    files = [row for row in files if row[2] > 0]
    for row_id, file_name, count in files:
        label = (file_name or f"محاضرة {row_id}")[:42]
        keyboard.add(InlineKeyboardButton(f"📄 {label} ({count})", callback_data=f"quiz_file:{row_id}"))
    keyboard.add(InlineKeyboardButton("↩️ رجوع", callback_data="quiz_home"))
    add_home_button(keyboard)
    current_screen[chat_id] = ("quiz_subject", index)
    send_tracked(chat_id, f"📖 {subject}\n\nالأسئلة المتاحة: {total}\nاختر نطاق الاختبار:", keyboard)


def setup_quiz(chat_id, subject, file_row_id=None):
    if file_row_id is None:
        count = conn.execute("SELECT COUNT(*) FROM quiz_questions WHERE subject=? AND is_active=1", (subject,)).fetchone()[0]
    else:
        count = conn.execute("SELECT COUNT(*) FROM quiz_questions WHERE subject=? AND is_active=1 AND (file_row_id=? OR file_row_id IS NULL)", (subject, file_row_id)).fetchone()[0]
    if not count:
        send_tracked(chat_id, "لا توجد أسئلة معتمدة لهذا الاختيار حتى الآن.", back_keyboard())
        return
    quiz_setup_state[chat_id] = {"subject": subject, "file_row_id": file_row_id, "available": count}
    keyboard = InlineKeyboardMarkup(row_width=2)
    for n in (5, 10, 20):
        if count >= n:
            keyboard.add(InlineKeyboardButton(f"{n} أسئلة", callback_data=f"quiz_count:{n}"))
    keyboard.add(InlineKeyboardButton(f"كل الأسئلة ({count})", callback_data="quiz_count:all"))
    keyboard.add(InlineKeyboardButton("↩️ رجوع", callback_data="back"))
    send_tracked(chat_id, f"⚙️ إعداد الاختبار\n\nعدد الأسئلة المتاحة: {count}\nاختر عدد الأسئلة:", keyboard)


def _quiz_begin_attempt(chat_id, user_id, count, reveal_mode):
    setup = quiz_setup_state.get(chat_id)
    if not setup:
        send_tracked(chat_id, "انتهت جلسة إعداد الاختبار. ابدأ من جديد.", back_keyboard())
        return
    subject, file_row_id = setup["subject"], setup["file_row_id"]
    if file_row_id is None:
        rows = conn.execute("SELECT id FROM quiz_questions WHERE subject=? AND is_active=1", (subject,)).fetchall()
    else:
        rows = conn.execute("SELECT id FROM quiz_questions WHERE subject=? AND is_active=1 AND (file_row_id=? OR file_row_id IS NULL)", (subject, file_row_id)).fetchall()
    ids = [r[0] for r in rows]
    if not ids:
        send_tracked(chat_id, "لم تعد هناك أسئلة متاحة لهذا الاختبار.", back_keyboard())
        return
    random.shuffle(ids)
    ids = ids[:min(int(count), len(ids))]
    cur = conn.execute("""
        INSERT INTO quiz_attempts(user_id,subject,total_questions,reveal_mode,question_ids,current_index,created_at)
        VALUES(?,?,?,?,?,?,?)
    """, (user_id, subject, len(ids), reveal_mode, json.dumps(ids), 0, _quiz_now()))
    conn.commit()
    attempt_id = cur.lastrowid
    quiz_setup_state.pop(chat_id, None)
    quiz_runtime[chat_id] = {"attempt_id": attempt_id, "user_id": user_id, "question_ids": ids, "index": 0, "reveal_mode": reveal_mode, "answered": False}
    send_tracked(chat_id, f"🚀 بدأ الاختبار التدريبي\nالمادة: {subject}\nعدد الأسئلة: {len(ids)}\nطريقة عرض الحلول: {'بعد كل سؤال' if reveal_mode == 'each' else 'بعد التسليم'}", back_keyboard())
    _quiz_show_current(chat_id)


def _quiz_show_current(chat_id):
    runtime = quiz_runtime.get(chat_id)
    if not runtime:
        return
    ids = runtime["question_ids"]
    index = runtime["index"]
    if index >= len(ids):
        _quiz_finish_attempt(chat_id)
        return
    qid = ids[index]
    row = conn.execute("SELECT question_type,question_text FROM quiz_questions WHERE id=? AND is_active=1", (qid,)).fetchone()
    if not row:
        runtime["index"] += 1
        _quiz_show_current(chat_id)
        return
    qtype, question = row
    keyboard = InlineKeyboardMarkup()
    if qtype in ("mcq", "tf"):
        options = conn.execute("SELECT id,option_text FROM quiz_options WHERE question_id=? ORDER BY id", (qid,)).fetchall()
        options = list(options)
        random.shuffle(options)
        for option_id, option_text in options:
            keyboard.add(InlineKeyboardButton(option_text[:60], callback_data=f"qans:{runtime['attempt_id']}:{qid}:{option_id}"))
    else:
        keyboard.add(InlineKeyboardButton("✍️ كتابة الإجابة", callback_data=f"qfill:{runtime['attempt_id']}:{qid}"))
    keyboard.add(InlineKeyboardButton("🏁 إنهاء الاختبار", callback_data=f"qfinish:{runtime['attempt_id']}"))
    send_tracked(chat_id, f"📝 السؤال {index+1} من {len(ids)}\n\n{question}", keyboard)


def _quiz_record_answer(chat_id, attempt_id, question_id, answer_text, is_correct):
    runtime = quiz_runtime.get(chat_id)
    if not runtime or runtime["attempt_id"] != attempt_id or runtime.get("answered"):
        return False
    attempt = conn.execute("SELECT user_id,status FROM quiz_attempts WHERE id=?", (attempt_id,)).fetchone()
    if not attempt or attempt[1] != "in_progress":
        return False
    if runtime and attempt[0] != runtime["user_id"]:
        return False
    points = 1.0 if is_correct else 0.0
    conn.execute("""
        INSERT OR REPLACE INTO quiz_answers(attempt_id,question_id,answer_text,is_correct,points_awarded,answered_at)
        VALUES(?,?,?,?,?,?)
    """, (attempt_id, question_id, answer_text[:1000], int(is_correct), points, _quiz_now()))
    conn.commit()
    return True


def _quiz_after_answer(chat_id, attempt_id, question_id, answer_text, is_correct):
    runtime = quiz_runtime.get(chat_id)
    if not runtime or runtime["attempt_id"] != attempt_id:
        return
    if not _quiz_record_answer(chat_id, attempt_id, question_id, answer_text, is_correct):
        return
    runtime["answered"] = True
    if runtime["reveal_mode"] == "each":
        row = conn.execute("SELECT explanation FROM quiz_questions WHERE id=?", (question_id,)).fetchone()
        correct_text = _quiz_correct_answer_text(question_id)
        result = "✅ إجابة صحيحة!" if is_correct else f"❌ إجابة غير صحيحة.\nالإجابة الصحيحة: {correct_text}"
        if row and row[0]:
            result += "\n\n💡 التفسير: " + row[0]
    else:
        result = "تم تسجيل إجابتك. ستظهر الحلول بعد تسليم الاختبار."
    keyboard = InlineKeyboardMarkup()
    keyboard.add(InlineKeyboardButton("السؤال التالي ➡️", callback_data=f"quiznext:{attempt_id}"))
    send_tracked(chat_id, result, keyboard)


def _quiz_correct_answer_text(question_id):
    row = conn.execute("SELECT option_text FROM quiz_options WHERE question_id=? AND is_correct=1", (question_id,)).fetchone()
    if row:
        return row[0]
    rows = conn.execute("SELECT answer_text FROM quiz_accepted_answers WHERE question_id=?", (question_id,)).fetchall()
    return " / ".join(x[0] for x in rows) if rows else "غير محددة"


def _quiz_finish_attempt(chat_id):
    runtime = quiz_runtime.pop(chat_id, None)
    if not runtime:
        return
    attempt_id = runtime["attempt_id"]
    user_id = runtime["user_id"]
    total = len(runtime["question_ids"])
    answered = conn.execute("SELECT COUNT(*) FROM quiz_answers WHERE attempt_id=?", (attempt_id,)).fetchone()[0]
    score = conn.execute("SELECT COALESCE(SUM(points_awarded),0) FROM quiz_answers WHERE attempt_id=?", (attempt_id,)).fetchone()[0]
    percent = (score / total * 100) if total else 0
    conn.execute("UPDATE quiz_attempts SET status='finished',score=?,finished_at=? WHERE id=?", (score, _quiz_now(), attempt_id))
    conn.commit()
    cur = conn.execute("INSERT OR IGNORE INTO quiz_public_ids(user_id) VALUES(?)", (user_id,))
    conn.commit()
    alias_row = conn.execute("SELECT id,public_alias FROM quiz_public_ids WHERE user_id=?", (user_id,)).fetchone()
    alias = alias_row[1]
    if not alias:
        alias = f"طالب {alias_row[0]:03d}"
        conn.execute("UPDATE quiz_public_ids SET public_alias=? WHERE user_id=?", (alias, user_id))
        conn.commit()
    subject = conn.execute("SELECT subject FROM quiz_attempts WHERE id=?", (attempt_id,)).fetchone()[0]
    summary = (f"🏁 انتهى الاختبار التدريبي\n\n📚 المادة: {subject}\n"
               f"📝 الإجابات: {answered}/{total}\n✅ الدرجة: {score:g}/{total}\n"
               f"📊 النسبة: {percent:.1f}%\n🕶️ معرفك في الترتيب المجهول: {alias}")
    keyboard = InlineKeyboardMarkup()
    keyboard.add(InlineKeyboardButton("🏆 لوحة المتصدرين", callback_data="quiz_leaderboard"))
    keyboard.add(InlineKeyboardButton("🔁 اختبار جديد", callback_data="quiz_home"))
    keyboard.add(InlineKeyboardButton("🏠 القائمة الرئيسية", callback_data="main_menu"))
    send_tracked(chat_id, summary, keyboard)
    if runtime["reveal_mode"] == "end":
        for qid in runtime["question_ids"]:
            qrow = conn.execute("SELECT question_text,explanation FROM quiz_questions WHERE id=?", (qid,)).fetchone()
            if not qrow:
                continue
            answer_row = conn.execute("SELECT answer_text,is_correct FROM quiz_answers WHERE attempt_id=? AND question_id=?", (attempt_id, qid)).fetchone()
            qtext, explanation = qrow
            user_answer = answer_row[0] if answer_row else "لم تجب"
            correct = bool(answer_row and answer_row[1])
            correct_text = _quiz_correct_answer_text(qid)
            review = f"📌 {qtext}\nإجابتك: {user_answer}\nالإجابة الصحيحة: {correct_text}\n{'✅ صحيح' if correct else '❌ خطأ'}"
            if explanation:
                review += "\nالتفسير: " + explanation
            send_tracked(chat_id, review[:3900])


def _quiz_my_results(chat_id, user_id):
    rows = conn.execute("""
        SELECT id,subject,score,total_questions,created_at
        FROM quiz_attempts WHERE user_id=? AND status='finished'
        ORDER BY id DESC LIMIT 10
    """, (user_id,)).fetchall()
    if not rows:
        send_tracked(chat_id, "📊 لم تُسجل لك محاولات مكتملة بعد.", back_keyboard())
        return
    lines = ["📊 آخر نتائجك\n"]
    for attempt_id, subject, score, total, created in rows:
        pct = (score / total * 100) if total else 0
        lines.append(f"• {subject}\n  {score:g}/{total}  |  {pct:.1f}%  |  {created}")
    send_tracked(chat_id, "\n".join(lines)[:3900], back_keyboard())


def _quiz_review_errors(chat_id, user_id):
    attempt = conn.execute("SELECT id,subject FROM quiz_attempts WHERE user_id=? AND status='finished' ORDER BY id DESC LIMIT 1", (user_id,)).fetchone()
    if not attempt:
        send_tracked(chat_id, "لا توجد محاولة مكتملة لمراجعتها بعد.", back_keyboard())
        return
    attempt_id, subject = attempt
    rows = conn.execute("""
        SELECT q.id,q.question_text,a.answer_text
        FROM quiz_answers a JOIN quiz_questions q ON q.id=a.question_id
        WHERE a.attempt_id=? AND a.is_correct=0 ORDER BY a.id
    """, (attempt_id,)).fetchall()
    if not rows:
        send_tracked(chat_id, f"🎉 لا توجد إجابات خاطئة في آخر اختبار لك في مادة {subject}.", back_keyboard())
        return
    send_tracked(chat_id, f"🧠 مراجعة أخطاء آخر اختبار: {subject}")
    for qid, question, answer in rows:
        correct = _quiz_correct_answer_text(qid)
        explanation = conn.execute("SELECT explanation FROM quiz_questions WHERE id=?", (qid,)).fetchone()[0]
        body = f"❌ {question}\nإجابتك: {answer or 'لم تجب'}\nالإجابة الصحيحة: {correct}"
        if explanation:
            body += "\nالتفسير: " + explanation
        send_tracked(chat_id, body[:3900])


def _quiz_leaderboard(chat_id):
    rows = conn.execute("""
        SELECT p.public_alias, MAX(a.score * 100.0 / NULLIF(a.total_questions,0)) AS best
        FROM quiz_public_ids p JOIN quiz_attempts a ON a.user_id=p.user_id
        WHERE a.status='finished' GROUP BY p.user_id,p.public_alias
        ORDER BY best DESC LIMIT 10
    """).fetchall()
    if not rows:
        send_tracked(chat_id, "🏆 لا توجد نتائج مسجلة حتى الآن.", back_keyboard())
        return
    lines = ["🏆 لوحة المتصدرين المجهولة\n"]
    lines += [f"{i}. {alias or 'طالب'}  |  {score:.1f}%" for i, (alias, score) in enumerate(rows, 1)]
    send_tracked(chat_id, "\n".join(lines), back_keyboard())


def _quiz_ai_build_chunks(file_rows, desired_count):
    """Read PDF (text or scanned), DOCX, PPTX and text files into source-labelled chunks."""
    pages = []
    visual_chunks = []
    skipped = []
    total_chars = 0
    inline_total_bytes = 0
    truncated = False
    for file_row_id, file_id, file_type, file_name in file_rows:
        if total_chars >= 150000:
            truncated = True
            break
        name = file_name or f"محاضرة {file_row_id}"
        if file_type != "document":
            skipped.append(name + " (ليس مستنداً نصياً)")
            continue
        extension = os.path.splitext(name)[1].lower()
        if extension not in (".pdf", ".docx", ".pptx", ".txt", ".md", ".csv", ".rtf"):
            skipped.append(name + " (صيغة غير مدعومة؛ ملفات Word القديمة DOC تحتاج التحويل إلى DOCX)")
            continue
        try:
            info = bot.get_file(file_id)
            raw = bot.download_file(info.file_path)
            if not raw or len(raw) > 15 * 1024 * 1024:
                skipped.append(name + " (فارغ أو أكبر من 15 MB)")
                continue
            if extension == ".pdf":
                extracted_pages = []
                page_count = 1
                if PdfReader is not None:
                    try:
                        reader = PdfReader(io.BytesIO(raw), strict=False)
                        page_count = max(1, len(reader.pages))
                        for page_no, page in enumerate(reader.pages, start=1):
                            try:
                                page_text = (page.extract_text() or "").strip()
                            except Exception:
                                page_text = ""
                            if page_text:
                                extracted_pages.append((page_no, page_text))
                    except Exception as error:
                        skipped.append(f"{name} (تعذر تحليل بنية PDF نصياً: {str(error)[:90]})")
                # If every page has selectable text, use the cheaper local extraction.
                # If even one page is scanned/image-only, send the complete PDF to Gemini
                # so mixed PDFs do not silently lose their image-only pages.
                if extracted_pages and len(extracted_pages) == page_count:
                    for page_no, page_text in extracted_pages:
                        header = f"\n[SOURCE_ID:{file_row_id} | FILE:{name[:120]} | PAGE:{page_no}]\n"
                        piece = (header + page_text).strip()
                        if len(piece) > 14000:
                            piece = piece[:14000]
                        if total_chars + len(piece) > 150000:
                            piece = piece[:max(0, 150000 - total_chars)]
                            truncated = True
                        if piece:
                            pages.append({"text": piece, "source_id": file_row_id, "source_name": name, "page": page_no})
                            total_chars += len(piece)
                        if truncated:
                            break
                else:
                    # Gemini can visually read scanned/image-only and mixed PDF pages directly.
                    if len(raw) > 12 * 1024 * 1024 or inline_total_bytes + len(raw) > 12 * 1024 * 1024:
                        skipped.append(name + " (PDF مصوّر أو مختلط؛ حجم ملفات PDF المرئية تجاوز حد 12 MB للعملية. اضغطه أو قسّمه)")
                        continue
                    inline_total_bytes += len(raw)
                    source = {"id": file_row_id, "name": name, "pages": list(range(1, page_count + 1)), "visual": True}
                    visual_chunks.append({"text": "", "sources": [source], "inline_files": [{"mime_type": "application/pdf", "data": base64.b64encode(raw).decode("ascii")}], "chunk_index": len(visual_chunks)})
                    if PdfReader is None:
                        skipped.append(name + " (لم تتوفر قراءة النص محلياً؛ أُرسل PDF مباشرة إلى Gemini للقراءة البصرية)")
            elif extension in (".docx", ".pptx"):
                extracted = extract_office_text(raw, extension)
                if not extracted:
                    skipped.append(name + " (لم يمكن استخراج نص المستند)")
                    continue
                tagged = f"\n[SOURCE_ID:{file_row_id} | FILE:{name[:120]} | PAGE:1]\n{extracted}"
                for offset in range(0, len(tagged), 14000):
                    piece = tagged[offset:offset + 14000]
                    if total_chars + len(piece) > 150000:
                        piece = piece[:max(0, 150000 - total_chars)]
                        truncated = True
                    if piece:
                        pages.append({"text": piece, "source_id": file_row_id, "source_name": name, "page": 1})
                        total_chars += len(piece)
                    if truncated:
                        break
            elif extension in (".txt", ".md", ".csv"):
                extracted = raw.decode("utf-8-sig", errors="replace").strip()
                if not extracted:
                    skipped.append(name + " (ملف نصي فارغ)")
                    continue
                tagged = f"\n[SOURCE_ID:{file_row_id} | FILE:{name[:120]} | PAGE:1]\n{extracted}"
                for offset in range(0, len(tagged), 14000):
                    piece = tagged[offset:offset + 14000]
                    if total_chars + len(piece) > 150000:
                        piece = piece[:max(0, 150000 - total_chars)]
                        truncated = True
                    if piece:
                        pages.append({"text": piece, "source_id": file_row_id, "source_name": name, "page": 1})
                        total_chars += len(piece)
                    if truncated:
                        break
            elif extension == ".rtf":
                raw_text = raw.decode("utf-8", errors="replace")
                extracted = re.sub(r"\\'[0-9a-fA-F]{2}", " ", raw_text)
                extracted = re.sub(r"\\[a-zA-Z]+-?\d* ?|[{}]", " ", extracted)
                extracted = re.sub(r"\s+", " ", extracted).strip()
                if not extracted:
                    skipped.append(name + " (تعذر استخراج نص RTF)")
                    continue
                tagged = f"\n[SOURCE_ID:{file_row_id} | FILE:{name[:120]} | PAGE:1]\n{extracted}"
                pages.append({"text": tagged[:14000], "source_id": file_row_id, "source_name": name, "page": 1})
                total_chars += min(len(tagged), 14000)
            if truncated:
                break
        except Exception as error:
            skipped.append(f"{name} (تعذر قراءته: {str(error)[:100]})")
    if not pages and not visual_chunks:
        raise ValueError("لم أتمكن من استخراج نص قابل للقراءة. تأكد من أن الملفات سليمة، أو أن PDF المصوّر لا يتجاوز 12 MB.")

    packed = []
    current = []
    current_len = 0
    for page in pages:
        if current and current_len + len(page["text"]) > 18000:
            packed.append(current)
            current, current_len = [], 0
        current.append(page)
        current_len += len(page["text"])
    if current:
        packed.append(current)

    result = []
    for index, group in enumerate(packed):
        text_blob = "\n\n".join(item["text"] for item in group)
        source_map = {}
        for item in group:
            source_key = str(item["source_id"])
            source_map.setdefault(source_key, {"id": item["source_id"], "name": item["source_name"], "pages": []})
            if item["page"] not in source_map[source_key]["pages"]:
                source_map[source_key]["pages"].append(item["page"])
        result.append({"text": text_blob, "sources": list(source_map.values()), "inline_files": [], "chunk_index": index})
    result.extend(visual_chunks)
    if truncated:
        skipped.append("تم بلوغ حد المعالجة الآمن (150 ألف حرف)، لذلك قد لا تدخل بعض الصفحات اللاحقة في التوليد.")
    return result, skipped


def _quiz_ai_json_from_gemini(prompt, inline_files=None):
    if not GEMINI_API_KEY:
        raise AIProviderError("Gemini", "missing_key", "GEMINI_API_KEY is not configured")
    parts = [{"text": prompt}]
    for inline_file in (inline_files or []):
        parts.append({"inline_data": {"mime_type": inline_file["mime_type"], "data": inline_file["data"]}})
    payload = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {
            "temperature": 0.2,
            "maxOutputTokens": 8192,
            "responseMimeType": "application/json"
        }
    }
    headers = {"Content-Type": "application/json", "x-goog-api-key": GEMINI_API_KEY}
    last_error = None
    for model in _gemini_model_candidates():
        try:
            data = _retry_post("Gemini", GEMINI_URL.format(model=model), headers, payload, retries=2, timeout=(10, 90))
            raw = _extract_gemini_answer(data)
            if not raw:
                raise AIProviderError("Gemini", "empty", "No JSON response")
            raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.I)
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                start, end = raw.find("{"), raw.rfind("}")
                if start < 0 or end <= start:
                    raise AIProviderError("Gemini", "invalid_json", "Model response was not valid JSON")
                parsed = json.loads(raw[start:end + 1])
            if not isinstance(parsed, dict) or not isinstance(parsed.get("questions"), list):
                raise AIProviderError("Gemini", "invalid_schema", "JSON must contain a questions array")
            return parsed
        except AIProviderError as error:
            last_error = error
            if str(error.status) in ("429", "402"):
                raise
            if str(error.status) not in ("404", "400", "500", "502", "503", "504", "timeout", "connection", "empty", "invalid_json", "invalid_schema"):
                raise
            print(f"Quiz generator Gemini model {model} failed: {error}")
    raise last_error or AIProviderError("Gemini", "unknown", "No model available")


def _quiz_ai_allocate(total, ratio):
    raw = {key: total * weight for key, weight in ratio.items()}
    result = {key: int(value) for key, value in raw.items()}
    remaining = total - sum(result.values())
    for key, _ in sorted(raw.items(), key=lambda pair: pair[1] - int(pair[1]), reverse=True)[:remaining]:
        result[key] += 1
    return result


def _quiz_ai_weighted_sequence(total, ratio):
    """Create a deterministic sequence whose aggregate counts match the requested ratios."""
    targets = _quiz_ai_allocate(total, ratio)
    used = {key: 0 for key in ratio}
    sequence = []
    for position in range(1, total + 1):
        candidates = [key for key in ratio if used[key] < targets[key]]
        chosen = max(candidates, key=lambda key: (position * ratio[key]) - used[key])
        used[chosen] += 1
        sequence.append(chosen)
    return sequence


def _quiz_ai_validate_questions(data, chunk, subject):
    valid = []
    errors = []
    allowed_sources = {str(source["id"]): source for source in chunk["sources"]}
    for number, item in enumerate(data.get("questions", []), start=1):
        if not isinstance(item, dict):
            errors.append(f"عنصر {number}: ليس كائناً صالحاً")
            continue
        qtype = str(item.get("type", "")).lower().strip()
        question = str(item.get("question", "")).strip()
        explanation = str(item.get("explanation", "")).strip()
        evidence = str(item.get("evidence", "")).strip()
        difficulty = str(item.get("difficulty", "medium")).lower().strip()
        if difficulty not in ("easy", "medium", "hard"):
            difficulty = "medium"
        if not question or len(question) < 8 or not evidence:
            errors.append(f"عنصر {number}: نص السؤال أو الدليل ناقص")
            continue
        source_id = str(item.get("source_id", ""))
        if source_id not in allowed_sources:
            errors.append(f"عنصر {number}: معرّف المصدر غير مطابق للمحاضرات المحددة")
            continue
        source_meta = allowed_sources[source_id]
        if source_meta.get("visual"):
            if len(evidence) < 8:
                errors.append(f"عنصر {number}: الدليل المستخرج من PDF المصوّر قصير أو غير واضح")
                continue
        elif _quiz_normalize_answer(evidence) not in _quiz_normalize_answer(chunk["text"]):
            errors.append(f"عنصر {number}: الدليل المرفق غير موجود حرفياً في النص المستخرج")
            continue
        try:
            source_page = int(item.get("source_page") or allowed_sources[source_id]["pages"][0])
        except Exception:
            source_page = allowed_sources[source_id]["pages"][0]
        if source_page not in allowed_sources[source_id]["pages"]:
            source_page = allowed_sources[source_id]["pages"][0]
        payload = {"type": qtype, "question": question, "explanation": explanation,
                   "difficulty": difficulty, "source_page": source_page,
                   "source_evidence": evidence[:1200], "source_label": allowed_sources[source_id]["name"],
                   "generation_source": "gemini"}
        if qtype == "mcq":
            options = item.get("options")
            answer = str(item.get("answer", "")).strip().upper()
            if not isinstance(options, list) or len(options) != 4:
                errors.append(f"عنصر {number}: سؤال MCQ لا يحتوي أربعة خيارات")
                continue
            clean_options = []
            for option in options:
                if isinstance(option, dict):
                    label = str(option.get("label", "")).strip().upper()
                    text = str(option.get("text", "")).strip()
                else:
                    label, text = "", str(option).strip()
                clean_options.append((label, text))
            labels = [x[0] for x in clean_options]
            if answer not in ("A", "B", "C", "D") or set(labels) != {"A", "B", "C", "D"} or any(not x[1] for x in clean_options):
                errors.append(f"عنصر {number}: خيارات أو إجابة MCQ غير صالحة")
                continue
            payload["options"] = [{"text": text, "correct": label == answer} for label, text in clean_options]
            payload["answers"] = []
        elif qtype == "tf":
            answer = str(item.get("answer", "")).strip().lower()
            if answer in ("true", "صح", "صحيح"):
                is_true = True
            elif answer in ("false", "خطأ", "خطا", "خاطئ"):
                is_true = False
            else:
                errors.append(f"عنصر {number}: إجابة صح/خطأ غير صالحة")
                continue
            payload["options"] = [{"text": "صح", "correct": is_true}, {"text": "خطأ", "correct": not is_true}]
            payload["answers"] = []
        elif qtype == "fill":
            answers = item.get("answers")
            if isinstance(answers, str):
                answers = [answers]
            if not isinstance(answers, list):
                errors.append(f"عنصر {number}: إجابات ملء الفراغ غير صالحة")
                continue
            answers = [str(value).strip() for value in answers if str(value).strip()]
            if not answers:
                errors.append(f"عنصر {number}: لا توجد إجابة مقبولة")
                continue
            payload["options"] = []
            payload["answers"] = answers[:8]
        else:
            errors.append(f"عنصر {number}: نوع سؤال غير مدعوم")
            continue
        payload["source_file_row_id"] = int(source_id)
        valid.append(payload)
    return valid, errors


def _quiz_ai_run_job(chat_id, job_id):
    row = conn.execute("SELECT subject,admin_id,requested_count,chunks_json,next_chunk,generated_count,status FROM quiz_ai_jobs WHERE job_id=?", (job_id,)).fetchone()
    if not row:
        send_tracked(chat_id, "لم أجد عملية التوليد المطلوبة.", back_keyboard())
        return
    subject, admin_id, requested_count, chunks_json, next_chunk, generated_count, status = row
    if int(admin_id) != chat_id and not is_admin(chat_id):
        return
    chunks = json.loads(chunks_json)
    if next_chunk >= len(chunks):
        conn.execute("UPDATE quiz_ai_jobs SET status='review' WHERE job_id=?", (job_id,))
        conn.commit()
        _quiz_ai_show_job_summary(chat_id, job_id)
        return
    conn.execute("UPDATE quiz_ai_jobs SET status='running',last_error='' WHERE job_id=?", (job_id,))
    conn.commit()
    for chunk_index in range(next_chunk, len(chunks)):
        chunk = chunks[chunk_index]
        target = int(chunk.get("target_count", 1))
        type_mix = chunk.get("type_mix") or _quiz_ai_allocate(target, {"mcq": .50, "tf": .25, "fill": .25})
        difficulty_mix = chunk.get("difficulty_mix") or _quiz_ai_allocate(target, {"easy": .30, "medium": .50, "hard": .20})
        source_lines = "\n".join(f"ID={x['id']} | FILE={x['name']} | PAGES={','.join(map(str,x['pages']))}" for x in chunk["sources"])
        prompt = (
            "أنت واضع أسئلة جامعية. أنشئ أسئلة اعتماداً حصراً على النص المرفق، ولا تستخدم معلومات خارجية. "
            "أعد JSON صالحاً فقط بالشكل {\"questions\":[...]}. لا تخترع حقائق أو إجابات. "
            "كل سؤال يجب أن يكون مدعوماً باقتباس حرفي قصير من النص في evidence، مع source_id وsource_page مطابقين للعلامات الموجودة. لا تعِد صياغة الدليل. "
            "الحقول لكل سؤال: type (mcq/tf/fill), question, options (لـ mcq أربعة عناصر كل منها {label:A-D,text}), answer (حرف A-D أو true/false), answers (لـ fill قائمة إجابات), explanation, difficulty (easy/medium/hard), source_id, source_page, evidence. "
            "أسئلة MCQ يجب أن تحتوي إجابة واحدة صحيحة فقط وخيارات غير متكررة. أسئلة الصح والخطأ يجب أن تكون واضحة وغير ملتبسة. "
            "سؤال ملء الفراغ يجب أن يحذف مصطلحاً أو قيمة أساسية من النص، وتكون الإجابة قصيرة ومحددة. "
            "تجنب تكرار الأسئلة أو اختبار الفكرة نفسها بصيغ متقاربة. لا تضع إجابات تعتمد على تخمين.\n\n"
            f"المادة: {subject}\nالمطلوب في هذه الدفعة: {target} سؤالاً بالضبط.\n"
            f"توزيع الأنواع: MCQ={type_mix['mcq']}, TF={type_mix['tf']}, FILL={type_mix['fill']}.\n"
            f"توزيع الصعوبة: easy={difficulty_mix['easy']}, medium={difficulty_mix['medium']}, hard={difficulty_mix['hard']}.\n"
            f"المصادر المسموح بها:\n{source_lines}\n\n"
            "إذا أُرفق ملف PDF مصوّر، اقرأ صفحاته بصرياً واستخرج منها الأسئلة، واكتب اقتباساً داعماً في evidence ورقم الصفحة الصحيح. "
            f"نص المحاضرات (إن توفر):\n{chunk['text']}"
        )
        try:
            result = _quiz_ai_json_from_gemini(prompt, chunk.get("inline_files"))
            valid, errors = _quiz_ai_validate_questions(result, chunk, subject)
            # Avoid exact/near duplicate questions against the current bank and this batch.
            existing = [r[0] for r in conn.execute("SELECT question_text FROM quiz_questions WHERE subject=?", (subject,)).fetchall()]
            for staged_row in conn.execute("SELECT payload_json FROM quiz_import_staging WHERE batch_id=?", (job_id,)).fetchall():
                try:
                    existing.append(json.loads(staged_row[0]).get("question", ""))
                except Exception:
                    pass
            seen = [re.sub(r"\W+", "", q.casefold()) for q in existing if q]
            accepted = []
            for payload in valid:
                norm = re.sub(r"\W+", "", payload["question"].casefold())
                if not norm or any(difflib.SequenceMatcher(None, norm, old).ratio() >= .90 for old in seen if old):
                    errors.append("تم استبعاد سؤال مكرر أو شديد التشابه.")
                    continue
                seen.append(norm)
                accepted.append(payload)
            for payload in accepted:
                file_row_id = payload.pop("source_file_row_id")
                if file_row_id < 0:
                    file_row_id = None
                conn.execute("INSERT INTO quiz_import_staging(batch_id,subject,payload_json,created_by,status,created_at,file_row_id) VALUES(?,?,?,?, 'pending', ?, ?)",
                             (job_id, subject, json.dumps(payload, ensure_ascii=False), admin_id, _quiz_now(), file_row_id))
            generated_count += len(accepted)
            conn.execute("UPDATE quiz_ai_jobs SET next_chunk=?,generated_count=?,status='running',last_error=? WHERE job_id=?",
                         (chunk_index + 1, generated_count, " | ".join(errors[:5])[:1000], job_id))
            conn.commit()
            send_tracked(chat_id, f"✅ اكتملت دفعة {chunk_index + 1}/{len(chunks)}.\nأُنشئ حتى الآن {generated_count} سؤالاً صالحاً للمراجعة.")
        except AIProviderError as error:
            status = "paused" if str(error.status) in ("429", "402") else "failed"
            conn.execute("UPDATE quiz_ai_jobs SET status=?,last_error=? WHERE job_id=?", (status, str(error)[:1000], job_id))
            conn.commit()
            keyboard = InlineKeyboardMarkup()
            keyboard.add(InlineKeyboardButton("▶️ استكمال التوليد", callback_data=f"qai_resume:{job_id}"))
            keyboard.add(InlineKeyboardButton("📋 مراجعة الأسئلة التي أُنشئت", callback_data=f"qai_review:{job_id}"))
            send_tracked(chat_id, f"⚠️ توقف التوليد عند الدفعة {chunk_index + 1}/{len(chunks)}.\nالسبب: {str(error)[:500]}\nالأسئلة السابقة محفوظة، ويمكن استكمال العملية لاحقاً.", keyboard)
            return
        except Exception as error:
            conn.execute("UPDATE quiz_ai_jobs SET status='failed',last_error=? WHERE job_id=?", (str(error)[:1000], job_id))
            conn.commit()
            keyboard = InlineKeyboardMarkup()
            keyboard.add(InlineKeyboardButton("▶️ إعادة المحاولة من الدفعة المتبقية", callback_data=f"qai_resume:{job_id}"))
            keyboard.add(InlineKeyboardButton("📋 مراجعة الأسئلة التي أُنشئت", callback_data=f"qai_review:{job_id}"))
            send_tracked(chat_id, f"حدث خطأ أثناء معالجة الدفعة {chunk_index + 1}. لم تُحذف النتائج السابقة.\n{str(error)[:350]}", keyboard)
            return
    conn.execute("UPDATE quiz_ai_jobs SET status='review' WHERE job_id=?", (job_id,))
    conn.commit()
    _quiz_ai_show_job_summary(chat_id, job_id)


def _quiz_ai_show_job_summary(chat_id, job_id):
    row = conn.execute("SELECT subject,requested_count,generated_count,status FROM quiz_ai_jobs WHERE job_id=?", (job_id,)).fetchone()
    if not row:
        return
    subject, requested, generated, status = row
    pending = conn.execute("SELECT COUNT(*) FROM quiz_import_staging WHERE batch_id=? AND status='pending'", (job_id,)).fetchone()[0]
    keyboard = InlineKeyboardMarkup()
    if pending:
        keyboard.add(InlineKeyboardButton(f"🔎 مراجعة الأسئلة ({pending})", callback_data=f"qai_review:{job_id}"))
    keyboard.add(InlineKeyboardButton("↩️ إدارة بنك الأسئلة", callback_data="quiz_admin"))
    send_tracked(chat_id, f"🧠 اكتملت عملية توليد الأسئلة.\nالمادة: {subject}\nالمطلوب: {requested}\nالأسئلة التي اجتازت الفحص الأولي: {generated}\nبانتظار مراجعتك: {pending}\nالحالة: {status}\n\nلم تتم إضافة أي سؤال إلى البنك حتى تعتمدَه.", keyboard)


def _quiz_ai_review_next(chat_id, job_id):
    row = conn.execute("SELECT id FROM quiz_import_staging WHERE batch_id=? AND status='pending' ORDER BY id LIMIT 1", (job_id,)).fetchone()
    if row:
        _quiz_show_import_review(chat_id, row[0], job_id)
    else:
        _quiz_ai_show_job_summary(chat_id, job_id)


def _quiz_ai_handle_source_upload(message):
    """Save a directly uploaded AI source file into the selected subject's lecture library."""
    chat_id = message.chat.id
    setup = quiz_ai_setup_state.get(chat_id)
    if not setup or not setup.get("awaiting_upload") or not is_admin(message.from_user.id):
        return False
    if not message.document:
        bot.reply_to(message, "أرسل الملف كمستند (Document)، وليس كصورة مضغوطة. الصيغ المدعومة: PDF وDOCX وTXT وMD وCSV وRTF.")
        return True
    file_name = message.document.file_name or "source.pdf"
    extension = os.path.splitext(file_name)[1].lower()
    allowed = {".pdf", ".docx", ".pptx", ".txt", ".md", ".csv", ".rtf"}
    if extension not in allowed:
        bot.reply_to(message, "صيغة الملف غير مدعومة. أرسل PDF أو Word بصيغة DOCX أو TXT / MD / CSV / RTF. ملفات DOC القديمة يجب حفظها بصيغة DOCX.")
        return True
    try:
        info = bot.get_file(message.document.file_id)
        raw = bot.download_file(info.file_path)
        if not raw or len(raw) > 15 * 1024 * 1024:
            bot.reply_to(message, "الملف فارغ أو يتجاوز حد 15 MB. أرسل نسخة أصغر.")
            return True
        subject = setup["subject"]
        cur = conn.execute("INSERT INTO files(subject,file_id,file_type,file_name) VALUES(?,?,?,?)",
                           (subject, message.document.file_id, "document", file_name))
        conn.commit()
        row_id = cur.lastrowid
        setup.update({"awaiting_upload": False, "available_ids": [row_id], "selected_ids": [row_id]})
        _quiz_ai_choose_count(chat_id)
        return True
    except Exception as error:
        print("AI source upload error:", error)
        bot.reply_to(message, "تعذر حفظ الملف. حاول مرة أخرى أو أرسل /quizcancel للإلغاء.")
        return True


def _quiz_ai_create_job_from_chunks(chat_id, subject, chunks, desired_count, skipped=None):
    if not chunks:
        send_tracked(chat_id, "لم أتمكن من تجهيز محتوى صالح للتوليد.", back_keyboard())
        return
    while len(chunks) > desired_count:
        merged = []
        for i in range(0, len(chunks), 2):
            if i + 1 >= len(chunks):
                merged.append(chunks[i])
                continue
            left, right = chunks[i], chunks[i + 1]
            sources = left.get("sources", []) + right.get("sources", [])
            source_map = {}
            for source in sources:
                key = str(source["id"])
                if key not in source_map:
                    source_map[key] = dict(source)
                else:
                    source_map[key]["pages"] = sorted(set(source_map[key].get("pages", []) + source.get("pages", [])))
            merged.append({
                "text": (left.get("text", "") + "\n\n" + right.get("text", "")).strip(),
                "sources": list(source_map.values()),
                "inline_files": left.get("inline_files", []) + right.get("inline_files", []),
                "chunk_index": len(merged)
            })
        chunks = merged
    base = desired_count // len(chunks)
    remainder = desired_count % len(chunks)
    for index, chunk in enumerate(chunks):
        chunk["target_count"] = base + (1 if index < remainder else 0)
    chunks = [chunk for chunk in chunks if chunk["target_count"] > 0]
    type_sequence = _quiz_ai_weighted_sequence(desired_count, {"mcq": .50, "tf": .25, "fill": .25})
    difficulty_sequence = _quiz_ai_weighted_sequence(desired_count, {"easy": .30, "medium": .50, "hard": .20})
    offset = 0
    for chunk in chunks:
        amount = chunk["target_count"]
        chunk["type_mix"] = {key: type_sequence[offset:offset + amount].count(key) for key in ("mcq", "tf", "fill")}
        chunk["difficulty_mix"] = {key: difficulty_sequence[offset:offset + amount].count(key) for key in ("easy", "medium", "hard")}
        offset += amount
    job_id = f"{chat_id}-{int(time.time())}"
    conn.execute("INSERT INTO quiz_ai_jobs(job_id,subject,admin_id,requested_count,chunks_json,next_chunk,generated_count,status,last_error,created_at) VALUES(?,?,?,?,?,0,0,'pending','',?)",
                 (job_id, subject, chat_id, desired_count, json.dumps(chunks, ensure_ascii=False), _quiz_now()))
    conn.commit()
    if skipped:
        send_tracked(chat_id, "⚠️ بعض الملفات لم تدخل في التوليد:\n" + "\n".join("• " + x for x in skipped[:8]))
    _quiz_ai_run_job(chat_id, job_id)


def _quiz_ai_start_generation_from_text(chat_id, subject, raw_text, desired_count):
    if not GEMINI_API_KEY:
        send_tracked(chat_id, "لا يوجد مفتاح Gemini مضبوط في إعدادات الاستضافة. أضف GEMINI_API_KEY ثم أعد تشغيل البوت.", back_keyboard())
        return
    source_id = -max(1, abs(int(chat_id)))
    source_name = "نص ملصوق من المسؤول"
    segments = [raw_text[i:i + 14000] for i in range(0, len(raw_text), 14000)]
    chunks = []
    for page_no, segment in enumerate(segments, start=1):
        tagged = f"[SOURCE_ID:{source_id} | FILE:{source_name} | PAGE:{page_no}]\n{segment}"
        chunks.append({"text": tagged, "sources": [{"id": source_id, "name": source_name, "pages": [page_no]}], "inline_files": [], "chunk_index": page_no - 1})
    send_tracked(chat_id, f"⏳ تم استلام النص. جارٍ تجهيز {len(segments)} جزءاً لإنشاء {desired_count} سؤالاً.")
    _quiz_ai_create_job_from_chunks(chat_id, subject, chunks, desired_count)


def _quiz_ai_start_generation(chat_id, subject, selected_file_ids, desired_count):
    if not GEMINI_API_KEY:
        send_tracked(chat_id, "لا يوجد مفتاح Gemini مضبوط في إعدادات الاستضافة. أضف GEMINI_API_KEY إلى متغيرات البيئة ثم أعد تشغيل البوت.", back_keyboard())
        return
    if not selected_file_ids:
        send_tracked(chat_id, "لم يتم تحديد أي محاضرة. اختر محاضرة واحدة على الأقل.", back_keyboard())
        return
    placeholders = ",".join("?" for _ in selected_file_ids)
    rows = conn.execute(f"SELECT id,file_id,file_type,file_name FROM files WHERE subject=? AND id IN ({placeholders}) ORDER BY id", [subject] + list(selected_file_ids)).fetchall()
    if not rows:
        send_tracked(chat_id, "لم أجد ملفات المحاضرات المحددة في قاعدة البيانات.", back_keyboard())
        return
    send_tracked(chat_id, f"⏳ بدأت قراءة {len(rows)} ملفاً لمادة {subject}. قد تستغرق العملية بعض الوقت حسب عدد الملفات.")
    try:
        chunks, skipped = _quiz_ai_build_chunks(rows, desired_count)
    except Exception as error:
        send_tracked(chat_id, f"تعذرت قراءة الملفات المحددة: {str(error)[:500]}", back_keyboard())
        return
    _quiz_ai_create_job_from_chunks(chat_id, subject, chunks, desired_count, skipped)


def _quiz_ai_show_file_selection(chat_id):
    setup = quiz_ai_setup_state.get(chat_id)
    if not setup:
        return
    rows = conn.execute("SELECT id,file_name FROM files WHERE subject=? AND id IN (%s) ORDER BY id" % ",".join("?" for _ in setup["available_ids"]), [setup["subject"]] + setup["available_ids"]).fetchall()
    keyboard = InlineKeyboardMarkup()
    selected = set(setup.get("selected_ids", []))
    for row_id, file_name in rows:
        mark = "☑️" if row_id in selected else "⬜"
        label = (file_name or f"محاضرة {row_id}")[:42]
        keyboard.add(InlineKeyboardButton(f"{mark} {label}", callback_data=f"qaitoggle:{row_id}"))
    keyboard.add(InlineKeyboardButton(f"✅ متابعة ({len(selected)} محددة)", callback_data="qaiselect_done"))
    keyboard.add(InlineKeyboardButton("↩️ رجوع", callback_data="qadmin_ai"))
    send_tracked(chat_id, f"📑 اختر محاضرة واحدة أو أكثر من مادة:\n{setup['subject']}\n\nاضغط على المحاضرة لتحديدها أو إلغاء تحديدها.", keyboard)


def _quiz_ai_choose_count(chat_id):
    keyboard = InlineKeyboardMarkup(row_width=3)
    for count in (10, 20, 30, 40, 50):
        keyboard.add(InlineKeyboardButton(str(count), callback_data=f"qaicount:{count}"))
    keyboard.add(InlineKeyboardButton("✍️ عدد مخصص", callback_data="qaicount:custom"))
    keyboard.add(InlineKeyboardButton("↩️ رجوع", callback_data="qadmin_ai"))
    setup = quiz_ai_setup_state.get(chat_id, {})
    source_count = len(setup.get("selected_ids") or setup.get("available_ids", []))
    source_label = f"عدد الملفات المختارة: {source_count}" if source_count else "مصدر المحتوى: نص ملصوق في المحادثة"
    send_tracked(chat_id, f"المادة: {setup.get('subject','')}\n{source_label}\n\nاختر عدد الأسئلة. الأنواع: 50% اختيار من متعدد، 25% صح وخطأ، 25% ملء فراغ. الصعوبة متدرجة.", keyboard)


def _quiz_ai_show_jobs(chat_id):
    rows = conn.execute("SELECT job_id,subject,requested_count,generated_count,status,created_at FROM quiz_ai_jobs ORDER BY created_at DESC LIMIT 10").fetchall()
    if not rows:
        send_tracked(chat_id, "لا توجد عمليات توليد سابقة.", back_keyboard())
        return
    keyboard = InlineKeyboardMarkup()
    lines = ["⏯️ عمليات التوليد السابقة"]
    for job_id, subject, requested, generated, status, created_at in rows:
        lines.append(f"• {subject}: {generated}/{requested} | {status} | {created_at}")
        if status in ("paused", "failed", "running", "pending"):
            keyboard.row(InlineKeyboardButton(f"▶️ استكمال {subject[:18]}", callback_data=f"qai_resume:{job_id}"), InlineKeyboardButton("🔎 مراجعة", callback_data=f"qai_review:{job_id}"))
        elif conn.execute("SELECT 1 FROM quiz_import_staging WHERE batch_id=? AND status='pending' LIMIT 1", (job_id,)).fetchone():
            keyboard.add(InlineKeyboardButton(f"🔎 مراجعة {subject[:25]}", callback_data=f"qai_review:{job_id}"))
    keyboard.add(InlineKeyboardButton("↩️ رجوع", callback_data="quiz_admin"))
    send_tracked(chat_id, "\n".join(lines), keyboard)


def _quiz_ai_menu(chat_id):
    keyboard = InlineKeyboardMarkup()
    keyboard.add(InlineKeyboardButton("📚 جميع محاضرات المادة", callback_data="qai_subject_all"))
    keyboard.add(InlineKeyboardButton("📑 اختيار محاضرة أو أكثر", callback_data="qai_subject_pick"))
    keyboard.add(InlineKeyboardButton("📤 رفع PDF / Word / TXT", callback_data="qai_upload_file"))
    keyboard.add(InlineKeyboardButton("📝 لصق نص في المحادثة", callback_data="qai_paste_text"))
    keyboard.add(InlineKeyboardButton("↩️ رجوع", callback_data="quiz_admin"))
    send_tracked(chat_id, "🧠 التوليد الذكي للأسئلة\n\nاختر جميع المحاضرات أو محاضرات محددة من المكتبة، أو ارفع ملفاً جديداً، أو الصق النص مباشرة في المحادثة.", keyboard)


def _quiz_admin_menu(chat_id):
    keyboard = InlineKeyboardMarkup()
    keyboard.add(InlineKeyboardButton("➕ إضافة أسئلة يدوياً", callback_data="qadmin_add"))
    keyboard.add(InlineKeyboardButton("📄 استيراد أسئلة من PDF", callback_data="qadmin_pdf"))
    keyboard.add(InlineKeyboardButton("🧠 توليد أسئلة بالذكاء الاصطناعي", callback_data="qadmin_ai"))
    keyboard.add(InlineKeyboardButton("⏯️ عمليات التوليد السابقة", callback_data="qadmin_ai_jobs"))
    keyboard.add(InlineKeyboardButton("📚 بنك الأسئلة والإحصائيات", callback_data="qadmin_bank"))
    keyboard.add(InlineKeyboardButton("🗂️ مراجعة / تعطيل الأسئلة", callback_data="qadmin_questions"))
    keyboard.add(InlineKeyboardButton("↩️ رجوع", callback_data="back"))
    add_home_button(keyboard)
    send_tracked(chat_id, "🛠️ إدارة Hard Study Quiz\n\nأضف الأسئلة يدوياً أو استوردها من PDF. لن تُضاف أسئلة PDF إلى البنك قبل مراجعتها واعتمادها.", keyboard)


def _quiz_admin_subject_keyboard(action):
    return subjects_keyboard(action)


def _quiz_show_bank(chat_id):
    rows = conn.execute("""
        SELECT subject,COUNT(*),SUM(CASE WHEN question_type='mcq' THEN 1 ELSE 0 END),
        SUM(CASE WHEN question_type='tf' THEN 1 ELSE 0 END),SUM(CASE WHEN question_type='fill' THEN 1 ELSE 0 END)
        FROM quiz_questions WHERE is_active=1 GROUP BY subject ORDER BY subject
    """).fetchall()
    if not rows:
        send_tracked(chat_id, "بنك الأسئلة فارغ حالياً. ابدأ بإضافة أسئلة أو استيراد PDF.", back_keyboard())
        return
    lines = ["📚 بنك الأسئلة\n"]
    for subject, total, mcq, tf, fill in rows:
        lines.append(f"• {subject}\n  المجموع: {total} | اختيار: {mcq or 0} | صح/خطأ: {tf or 0} | أكمل: {fill or 0}")
    total_all = conn.execute("SELECT COUNT(*) FROM quiz_questions WHERE is_active=1").fetchone()[0]
    send_tracked(chat_id, "\n".join(lines) + f"\n\nالإجمالي: {total_all} سؤال", back_keyboard())


def _quiz_admin_recent_questions(chat_id):
    rows = conn.execute("SELECT id,subject,question_text,question_type FROM quiz_questions WHERE is_active=1 ORDER BY id DESC LIMIT 15").fetchall()
    if not rows:
        send_tracked(chat_id, "لا توجد أسئلة نشطة في البنك.", back_keyboard())
        return
    keyboard = InlineKeyboardMarkup()
    for qid, subject, question, qtype in rows:
        label = f"{qid} | {question[:30]}"
        keyboard.row(InlineKeyboardButton(f"✏️ تعديل {label}"[:60], callback_data=f"qadmin_edit:{qid}"), InlineKeyboardButton(f"⏸️ تعطيل #{qid}", callback_data=f"qadmin_disable:{qid}"))
    keyboard.add(InlineKeyboardButton("↩️ رجوع", callback_data="quiz_admin"))
    send_tracked(chat_id, "🗂️ أحدث الأسئلة النشطة\nاضغط على السؤال لتعطيله من الاختبارات الجديدة. تبقى المحاولات السابقة محفوظة.", keyboard)


def _quiz_admin_start_manual(chat_id, subject, qtype, file_row_id=None):
    quiz_admin_state[chat_id] = {"subject": subject, "type": qtype, "file_row_id": file_row_id}
    template = (
        "أرسل السؤال وفق القالب التالي، ويمكنك إرسال أكثر من سؤال بفصلها بسطر يحتوي --- .\n\n"
        "Question: نص السؤال\nA) الخيار الأول\nB) الخيار الثاني\nC) الخيار الثالث\nD) الخيار الرابع\nAnswer: B\nExplanation: شرح الإجابة\n\n"
        "للصح والخطأ استخدم Answer: صح أو Answer: خطأ.\n"
        "لأكمل الفراغ استخدم Answer: إجابة أولى | إجابة بديلة.\n\n"
        "يمكن ترك Explanation فارغاً. اكتب (إنهاء) للخروج من وضع الإضافة."
    )
    send_tracked(chat_id, f"➕ إضافة أسئلة إلى: {subject}\nالنوع: {QUIZ_TYPES[qtype]}\n\n{template}", back_keyboard())


def _quiz_handle_admin_text(message):
    chat_id = message.chat.id
    state = quiz_admin_state.get(chat_id)
    if not state or not is_admin(message.from_user.id):
        return False
    raw = (message.text or "").strip()
    if raw.lower() in ("إنهاء", "انهاء", "done", "/quizcancel"):
        quiz_admin_state.pop(chat_id, None)
        send_tracked(chat_id, "تم إنهاء وضع إضافة الأسئلة.", back_keyboard())
        return True
    parsed, errors = _quiz_parse_blocks(raw, forced_type=state["type"])
    if state.get("edit_id"):
        if len(parsed) == 1 and not errors:
            try:
                _quiz_update_question(state["edit_id"], parsed[0])
                quiz_admin_state.pop(chat_id, None)
                bot.reply_to(message, f"✅ تم تحديث السؤال #{state['edit_id']} بنجاح.")
            except sqlite3.Error as error:
                bot.reply_to(message, f"تعذر تحديث السؤال: {str(error)[:250]}")
        else:
            detail = "\n".join(errors[:6]) or "أرسل سؤالاً واحداً فقط عند التعديل."
            bot.reply_to(message, "لم يتم تعديل السؤال.\n" + detail[:3000])
        return True
    saved = 0
    for item in parsed:
        try:
            _quiz_save_question(state["subject"], item, message.from_user.id, state.get("file_row_id"))
            saved += 1
        except sqlite3.Error as error:
            errors.append("تعذر حفظ سؤال: " + str(error)[:160])
    response = f"✅ تمت إضافة {saved} سؤال إلى بنك الأسئلة."
    if errors:
        response += "\n\n⚠️ ملاحظات المراجعة:\n" + "\n".join(errors[:8])
    response += "\n\nيمكنك إرسال مجموعة أخرى، أو اكتب (إنهاء)."
    bot.reply_to(message, response[:3900])
    return True


def _quiz_start_pdf_import(chat_id, subject, file_row_id=None):
    quiz_pdf_import_mode[chat_id] = {"subject": subject, "file_row_id": file_row_id}
    link_label = "أسئلة عامة للمادة" if file_row_id is None else "أسئلة المحاضرة المحددة"
    send_tracked(chat_id, f"📄 استيراد أسئلة PDF\nالمادة: {subject}\nالنطاق: {link_label}\n\nأرسل ملف PDF نصيّاً يحتوي الأسئلة بالقالب المعلن. يجب أن يتضمن كل سؤال إجابته الصحيحة. ستظهر الأسئلة للمراجعة قبل إضافتها.\n\nللإلغاء أرسل /quizcancel.", back_keyboard())


def _quiz_handle_pdf_upload(message):
    chat_id = message.chat.id
    scope = quiz_pdf_import_mode.get(chat_id)
    if not scope or not is_admin(message.from_user.id) or not message.document:
        return False
    name = (message.document.file_name or "").lower()
    if not name.endswith(".pdf"):
        bot.reply_to(message, "أرسل ملف PDF فقط، أو أرسل /quizcancel للإلغاء.")
        return True
    try:
        info = bot.get_file(message.document.file_id)
        raw = bot.download_file(info.file_path)
        text = extract_pdf_text(raw, max_chars=120000)
        if not text:
            bot.reply_to(message, "لم أستطع استخراج نص من الملف. قد يكون PDF مصوراً أو ممسوحاً ضوئياً. هذا الإصدار يستورد PDF النصي فقط، دون OCR أو ذكاء اصطناعي.")
            return True
        parsed, errors = _quiz_parse_blocks(text)
        subject = scope["subject"]
        file_row_id = scope.get("file_row_id")
        if not parsed:
            details = "\n".join(errors[:6]) or "لم يتم التعرف على أسئلة بالقالب المعتمد."
            bot.reply_to(message, "لم أعثر على أسئلة قابلة للاستيراد.\n\n" + details[:3000])
            return True
        batch_id = f"{message.from_user.id}-{int(time.time())}"
        for item in parsed:
            conn.execute("INSERT INTO quiz_import_staging(batch_id,subject,payload_json,created_by,created_at,status,file_row_id) VALUES(?,?,?,?,?,'pending',?)", (batch_id, subject, json.dumps(item, ensure_ascii=False), message.from_user.id, _quiz_now(), file_row_id))
        conn.commit()
        quiz_pdf_import_mode.pop(chat_id, None)
        pending = conn.execute("SELECT id FROM quiz_import_staging WHERE batch_id=? AND status='pending' ORDER BY id LIMIT 1", (batch_id,)).fetchone()
        msg = f"تم استخراج {len(parsed)} سؤال للمراجعة. لن يُضاف أي سؤال قبل اعتمادك."
        if errors:
            msg += f"\nملاحظات على {len(errors)} جزءاً لم يتم استيراده."
        bot.reply_to(message, msg)
        if pending:
            _quiz_show_import_review(chat_id, pending[0], batch_id)
    except Exception as error:
        print("Quiz PDF import error:", error)
        bot.reply_to(message, "حدث خطأ أثناء قراءة PDF. تأكد أن الملف سليم وحاول مجدداً.")
    return True


def _quiz_show_import_review(chat_id, staging_id, batch_id=None):
    row = conn.execute("SELECT subject,payload_json,batch_id,file_row_id FROM quiz_import_staging WHERE id=? AND status='pending'", (staging_id,)).fetchone()
    if not row:
        return
    subject, payload_json, batch_id, file_row_id = row
    payload = json.loads(payload_json)
    keyboard = InlineKeyboardMarkup(row_width=2)
    keyboard.row(InlineKeyboardButton("✅ اعتماد السؤال", callback_data=f"qimp_yes:{staging_id}"), InlineKeyboardButton("❌ تخطي", callback_data=f"qimp_no:{staging_id}"))
    keyboard.add(InlineKeyboardButton("إنهاء المراجعة", callback_data=f"qimp_done:{batch_id}"))
    options = ""
    if payload["options"]:
        options = "\n".join(f"{i+1}) {o['text']} {'✓' if o['correct'] else ''}" for i,o in enumerate(payload['options']))
    elif payload["answers"]:
        options = "الإجابات المقبولة: " + " / ".join(payload["answers"])
    source_note = ""
    if file_row_id:
        source_row = conn.execute("SELECT file_name FROM files WHERE id=?", (file_row_id,)).fetchone()
        source_name = source_row[0] if source_row else f"ملف #{file_row_id}"
        source_note = f"\nالمصدر: {source_name} | الصفحة: {payload.get('source_page') or 'غير محددة'}"
    elif payload.get("source_label"):
        source_note = f"\nالمصدر: {payload['source_label']} | الصفحة: {payload.get('source_page') or 'غير محددة'}"
    evidence_note = f"\nالدليل من المحاضرة: {payload.get('source_evidence')}" if payload.get('source_evidence') else ""
    difficulty_note = f"\nالصعوبة: {payload.get('difficulty', 'غير محددة')}" if payload.get('generation_source') == 'gemini' else ""
    body = f"🔎 مراجعة سؤال مستورد\nالمادة: {subject}\nالنوع: {QUIZ_TYPES[payload['type']]}{difficulty_note}{source_note}\n\n{payload['question']}\n\n{options}\n\nالتفسير: {payload.get('explanation') or 'غير مضاف'}{evidence_note}"
    send_tracked(chat_id, body[:3900], keyboard)


def handle_quiz_callback(call):
    data = call.data
    chat_id, user_id = call.message.chat.id, call.from_user.id
    if data == "quiz_home":
        bot.answer_callback_query(call.id)
        clean_messages(chat_id)
        show_quiz_home(chat_id)
        return True
    if data.startswith("quizsubject:"):
        bot.answer_callback_query(call.id)
        clean_messages(chat_id)
        show_quiz_subject(chat_id, int(data.split(":",1)[1]))
        return True
    if data.startswith("quiz_subject:"):
        bot.answer_callback_query(call.id)
        show_quiz_subject(chat_id, int(data.split(":",1)[1]))
        return True
    if data.startswith("quiz_all:"):
        bot.answer_callback_query(call.id)
        index = int(data.split(":",1)[1])
        if 0 <= index < len(SUBJECTS):
            setup_quiz(chat_id, SUBJECTS[index])
        return True
    if data.startswith("quiz_file:"):
        bot.answer_callback_query(call.id)
        row_id = int(data.split(":",1)[1])
        row = conn.execute("SELECT subject FROM files WHERE id=?", (row_id,)).fetchone()
        if row:
            setup_quiz(chat_id, row[0], row_id)
        else:
            send_tracked(chat_id, "لم تعد هذه المحاضرة موجودة.", back_keyboard())
        return True
    if data.startswith("quiz_count:"):
        bot.answer_callback_query(call.id)
        value = data.split(":",1)[1]
        setup = quiz_setup_state.get(chat_id)
        if not setup:
            return True
        count = setup["available"] if value == "all" else int(value)
        keyboard = InlineKeyboardMarkup()
        keyboard.add(InlineKeyboardButton("💡 إظهار الحل بعد كل سؤال", callback_data=f"quiz_reveal:each:{count}"))
        keyboard.add(InlineKeyboardButton("🏁 إظهار الحلول بعد التسليم", callback_data=f"quiz_reveal:end:{count}"))
        keyboard.add(InlineKeyboardButton("↩️ رجوع", callback_data="back"))
        send_tracked(chat_id, "متى تريد إظهار الإجابات الصحيحة والتفسيرات؟", keyboard)
        return True
    if data.startswith("quiz_reveal:"):
        bot.answer_callback_query(call.id)
        _, mode, count = data.split(":")
        _quiz_begin_attempt(chat_id, user_id, int(count), mode)
        return True
    if data.startswith("qans:"):
        bot.answer_callback_query(call.id)
        _, attempt_id, qid, option_id = data.split(":")
        attempt_id, qid, option_id = int(attempt_id), int(qid), int(option_id)
        runtime = quiz_runtime.get(chat_id)
        if not runtime or runtime["attempt_id"] != attempt_id or runtime.get("answered") or runtime["question_ids"][runtime["index"]] != qid:
            return True
        row = conn.execute("SELECT option_text,is_correct FROM quiz_options WHERE id=? AND question_id=?", (option_id,qid)).fetchone()
        if row:
            _quiz_after_answer(chat_id, attempt_id, qid, row[0], bool(row[1]))
        return True
    if data.startswith("qfill:"):
        bot.answer_callback_query(call.id)
        _, attempt_id, qid = data.split(":")
        runtime = quiz_runtime.get(chat_id)
        if runtime and runtime["attempt_id"] == int(attempt_id) and not runtime.get("answered") and runtime["question_ids"][runtime["index"]] == int(qid):
            quiz_fill_mode[chat_id] = (int(attempt_id), int(qid))
            send_tracked(chat_id, "✍️ أرسل إجابتك الآن برسالة نصية.", back_keyboard())
        return True
    if data.startswith("quiznext:"):
        bot.answer_callback_query(call.id)
        attempt_id = int(data.split(":",1)[1])
        runtime = quiz_runtime.get(chat_id)
        if runtime and runtime["attempt_id"] == attempt_id:
            if not runtime.get("answered"):
                send_tracked(chat_id, "أجب عن السؤال أولاً قبل الانتقال إلى السؤال التالي.")
                return True
            runtime["index"] += 1
            runtime["answered"] = False
            conn.execute("UPDATE quiz_attempts SET current_index=? WHERE id=?", (runtime["index"], attempt_id))
            conn.commit()
            _quiz_show_current(chat_id)
        return True
    if data.startswith("qfinish:"):
        bot.answer_callback_query(call.id)
        attempt_id = int(data.split(":",1)[1])
        runtime = quiz_runtime.get(chat_id)
        if runtime and runtime["attempt_id"] == attempt_id:
            quiz_fill_mode.pop(chat_id, None)
            _quiz_finish_attempt(chat_id)
        return True
    if data == "quiz_leaderboard":
        bot.answer_callback_query(call.id)
        _quiz_leaderboard(chat_id)
        return True
    if data == "quiz_my_results":
        bot.answer_callback_query(call.id)
        _quiz_my_results(chat_id, user_id)
        return True
    if data == "quiz_review_errors":
        bot.answer_callback_query(call.id)
        _quiz_review_errors(chat_id, user_id)
        return True
    if data == "quiz_admin":
        bot.answer_callback_query(call.id)
        if not is_admin(user_id):
            return True
        clean_messages(chat_id)
        _quiz_admin_menu(chat_id)
        return True
    if data == "qadmin_ai":
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        quiz_ai_setup_state.pop(chat_id, None)
        _quiz_ai_menu(chat_id)
        return True
    if data == "qadmin_ai_jobs":
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        _quiz_ai_show_jobs(chat_id)
        return True
    if data in ("qai_subject_all", "qai_subject_pick"):
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        mode = "all" if data.endswith("all") else "pick"
        quiz_ai_setup_state[chat_id] = {"mode": mode}
        send_tracked(chat_id, "اختر المادة التي تريد إنشاء الأسئلة منها:", _quiz_admin_subject_keyboard("qaisubject"))
        return True
    if data == "qai_paste_text":
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        send_tracked(chat_id, "اختر المادة التي سينتمي إليها النص:", _quiz_admin_subject_keyboard("qaitextsubject"))
        return True
    if data == "qaitext_done":
        if not is_admin(user_id):
            bot.answer_callback_query(call.id)
            return True
        setup = quiz_ai_setup_state.get(chat_id)
        if not setup or not setup.get("direct_text"):
            bot.answer_callback_query(call.id, "لم يتم استلام نص بعد.", show_alert=True)
            return True
        bot.answer_callback_query(call.id)
        setup["collecting_text"] = False
        _quiz_ai_choose_count(chat_id)
        return True
    if data == "qai_upload_file":
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        send_tracked(chat_id, "اختر المادة التي تريد إضافة الملف إليها:", _quiz_admin_subject_keyboard("qaiuploadsubject"))
        return True
    if data.startswith("qaitextsubject:"):
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        index = int(data.split(":", 1)[1])
        if not 0 <= index < len(SUBJECTS): return True
        quiz_ai_setup_state[chat_id] = {"mode": "direct_text", "subject": SUBJECTS[index], "awaiting_text": True}
        send_tracked(chat_id, f"📋 المادة: {SUBJECTS[index]}\n\nالصق نص المحاضرة أو المحتوى هنا في رسالة عادية. يمكن إرسال نص يصل إلى 150 ألف حرف.\nللإلغاء أرسل /quizcancel.", back_keyboard())
        return True
    if data.startswith("qaiuploadsubject:"):
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        index = int(data.split(":", 1)[1])
        if not 0 <= index < len(SUBJECTS): return True
        quiz_ai_setup_state[chat_id] = {"mode": "direct_upload", "subject": SUBJECTS[index], "awaiting_upload": True}
        send_tracked(chat_id, f"📤 المادة: {SUBJECTS[index]}\n\nأرسل ملف PDF (نصي أو مصوّر)، أو Word بصيغة DOCX، أو TXT / MD. سيتم حفظ الملف ضمن محاضرات المادة لاستخدامه في التوليد.\nللإلغاء أرسل /quizcancel.", back_keyboard())
        return True
    if data.startswith("qaisubject:"):
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        index = int(data.split(":", 1)[1])
        if not 0 <= index < len(SUBJECTS): return True
        subject = SUBJECTS[index]
        setup = quiz_ai_setup_state.get(chat_id, {})
        rows = conn.execute("SELECT id,file_name,file_type FROM files WHERE subject=? ORDER BY id", (subject,)).fetchall()
        supported_ext = (".pdf", ".docx", ".pptx", ".txt", ".md", ".csv", ".rtf")
        source_rows = [r for r in rows if r[2] == "document" and (r[1] or "").lower().endswith(supported_ext)]
        unsupported_count = len(rows) - len(source_rows)
        if not source_rows:
            send_tracked(chat_id, "لا توجد ملفات مدعومة في هذه المادة. يمكنك رفع PDF أو Word (DOCX) أو TXT، أو لصق النص مباشرة من قائمة التوليد الذكي.", back_keyboard())
            quiz_ai_setup_state.pop(chat_id, None)
            return True
        setup.update({"subject": subject, "subject_index": index, "available_ids": [r[0] for r in source_rows], "selected_ids": []})
        quiz_ai_setup_state[chat_id] = setup
        if unsupported_count:
            send_tracked(chat_id, f"ملاحظة: توجد {unsupported_count} ملفات أخرى غير مدعومة حالياً ولن تدخل في التوليد.")
        if setup.get("mode") == "all":
            _quiz_ai_choose_count(chat_id)
        else:
            _quiz_ai_show_file_selection(chat_id)
        return True
    if data.startswith("qaitoggle:"):
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        file_id = int(data.split(":", 1)[1])
        setup = quiz_ai_setup_state.get(chat_id)
        if not setup or file_id not in setup.get("available_ids", []): return True
        selected = setup.setdefault("selected_ids", [])
        if file_id in selected: selected.remove(file_id)
        else: selected.append(file_id)
        _quiz_ai_show_file_selection(chat_id)
        return True
    if data == "qaiselect_done":
        setup = quiz_ai_setup_state.get(chat_id)
        if not is_admin(user_id):
            bot.answer_callback_query(call.id)
            return True
        if not setup or not setup.get("selected_ids"):
            bot.answer_callback_query(call.id, "اختر محاضرة واحدة على الأقل.", show_alert=True)
            return True
        bot.answer_callback_query(call.id)
        _quiz_ai_choose_count(chat_id)
        return True
    if data.startswith("qaicount:"):
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        value = data.split(":", 1)[1]
        if value == "custom":
            quiz_ai_setup_state.setdefault(chat_id, {})["awaiting_count"] = True
            send_tracked(chat_id, "أرسل عدد الأسئلة المطلوب كرقم من 1 إلى 100. للإلغاء أرسل /quizcancel.", back_keyboard())
            return True
        try: count = int(value)
        except ValueError: return True
        setup = quiz_ai_setup_state.get(chat_id)
        if not setup: return True
        subject = setup["subject"]
        direct_text = setup.get("direct_text")
        selected = setup.get("selected_ids") or setup.get("available_ids", [])
        quiz_ai_setup_state.pop(chat_id, None)
        if direct_text:
            _quiz_ai_start_generation_from_text(chat_id, subject, direct_text, count)
        else:
            _quiz_ai_start_generation(chat_id, subject, selected, count)
        return True
    if data.startswith("qai_resume:"):
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        _quiz_ai_run_job(chat_id, data.split(":", 1)[1])
        return True
    if data.startswith("qai_review:"):
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        _quiz_ai_review_next(chat_id, data.split(":", 1)[1])
        return True
    if data == "qadmin_add":
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        send_tracked(chat_id, "اختر المادة التي تريد إضافة الأسئلة إليها:", _quiz_admin_subject_keyboard("qadminsubject"))
        return True
    if data.startswith("qadminsubject:"):
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        index = int(data.split(":",1)[1])
        if not 0 <= index < len(SUBJECTS): return True
        subject = SUBJECTS[index]
        keyboard = InlineKeyboardMarkup()
        keyboard.add(InlineKeyboardButton("📚 أسئلة عامة للمادة", callback_data=f"qadminfile:{index}:0"))
        rows = conn.execute("SELECT id,file_name FROM files WHERE subject=? ORDER BY id", (subject,)).fetchall()
        for row_id, file_name in rows:
            label = (file_name or f"محاضرة {row_id}")[:45]
            keyboard.add(InlineKeyboardButton(f"📄 {label}", callback_data=f"qadminfile:{index}:{row_id}"))
        keyboard.add(InlineKeyboardButton("↩️ رجوع", callback_data="quiz_admin"))
        send_tracked(chat_id, f"المادة: {subject}\nاربط الأسئلة بالمادة كلها أو بمحاضرة محددة:", keyboard)
        return True
    if data.startswith("qadminfile:"):
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        _, index, file_value = data.split(":")
        index, file_row_id = int(index), int(file_value)
        if not 0 <= index < len(SUBJECTS): return True
        quiz_admin_scope[chat_id] = {"subject": SUBJECTS[index], "file_row_id": file_row_id or None}
        keyboard = InlineKeyboardMarkup()
        for qtype, label in QUIZ_TYPES.items():
            keyboard.add(InlineKeyboardButton(label, callback_data=f"qadmintype:{qtype}:{index}"))
        send_tracked(chat_id, "اختر نوع السؤال:", keyboard)
        return True
    if data.startswith("qadmintype:"):
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        _, qtype, index = data.split(":")
        scope = quiz_admin_scope.pop(chat_id, {"subject": SUBJECTS[int(index)], "file_row_id": None})
        _quiz_admin_start_manual(chat_id, scope["subject"], qtype, scope.get("file_row_id"))
        return True
    if data == "qadmin_pdf":
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        send_tracked(chat_id, "اختر المادة التي تريد استيراد أسئلتها:", _quiz_admin_subject_keyboard("qadminpdfsubject"))
        return True
    if data.startswith("qadminpdfsubject:"):
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        index = int(data.split(":",1)[1])
        if not 0 <= index < len(SUBJECTS): return True
        subject = SUBJECTS[index]
        keyboard = InlineKeyboardMarkup()
        keyboard.add(InlineKeyboardButton("📚 أسئلة عامة للمادة", callback_data=f"qadminpdfscope:{index}:0"))
        for row_id, file_name in conn.execute("SELECT id,file_name FROM files WHERE subject=? ORDER BY id", (subject,)).fetchall():
            label = (file_name or f"محاضرة {row_id}")[:45]
            keyboard.add(InlineKeyboardButton(f"📄 {label}", callback_data=f"qadminpdfscope:{index}:{row_id}"))
        send_tracked(chat_id, f"المادة: {subject}\nحدد المحاضرة التي تنتمي إليها الأسئلة:", keyboard)
        return True
    if data.startswith("qadminpdfscope:"):
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        _, index, file_value = data.split(":")
        index, file_row_id = int(index), int(file_value)
        if 0 <= index < len(SUBJECTS):
            _quiz_start_pdf_import(chat_id, SUBJECTS[index], file_row_id or None)
        return True
    if data == "qadmin_bank":
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        _quiz_show_bank(chat_id)
        return True
    if data == "qadmin_questions":
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        _quiz_admin_recent_questions(chat_id)
        return True
    if data.startswith("qadmin_edit:"):
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        qid = int(data.split(":",1)[1])
        row = conn.execute("SELECT subject,file_row_id,question_type,question_text,explanation FROM quiz_questions WHERE id=? AND is_active=1", (qid,)).fetchone()
        if not row:
            send_tracked(chat_id, "السؤال غير موجود أو معطّل.", back_keyboard())
            return True
        subject, file_row_id, qtype, question, explanation = row
        quiz_admin_state[chat_id] = {"subject": subject, "file_row_id": file_row_id, "type": qtype, "edit_id": qid}
        send_tracked(chat_id, f"✏️ تعديل السؤال #{qid}\nأرسل السؤال كاملاً بالقالب نفسه، مع الخيارات والإجابة الصحيحة والتفسير.\n\nالسؤال الحالي: {question}\n\nأرسل سؤالاً واحداً فقط. للإلغاء أرسل /quizcancel.", back_keyboard())
        return True
    if data.startswith("qadmin_disable:"):
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        qid = int(data.split(":",1)[1])
        conn.execute("UPDATE quiz_questions SET is_active=0 WHERE id=?", (qid,))
        conn.commit()
        send_tracked(chat_id, f"تم تعطيل السؤال #{qid}. ستبقى نتائجه السابقة محفوظة.")
        _quiz_admin_recent_questions(chat_id)
        return True
    if data.startswith("qimp_yes:") or data.startswith("qimp_no:"):
        bot.answer_callback_query(call.id)
        if not is_admin(user_id):
            return True
        staging_id = int(data.split(":", 1)[1])
        try:
            # Serialize approval clicks and commit the question + staging status together.
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT subject,payload_json,batch_id,file_row_id "
                "FROM quiz_import_staging WHERE id=? AND status='pending'",
                (staging_id,)
            ).fetchone()
            if not row:
                conn.rollback()
                send_tracked(chat_id, "ℹ️ تمت معالجة هذا السؤال مسبقاً، لذلك لم أكرر إضافته.")
                return True
            subject, payload_json, batch_id, file_row_id = row
            if data.startswith("qimp_yes:"):
                _quiz_save_question(
                    subject, json.loads(payload_json), user_id, file_row_id, commit=False
                )
                status = "approved"
                note = "✅ تم اعتماد السؤال وإضافته إلى بنك الأسئلة."
            else:
                status = "skipped"
                note = "تم تخطي السؤال."
            updated = conn.execute(
                "UPDATE quiz_import_staging SET status=? WHERE id=? AND status='pending'",
                (status, staging_id)
            )
            if updated.rowcount != 1:
                raise sqlite3.IntegrityError("تمت معالجة السؤال من طلب آخر.")
            conn.commit()
        except Exception as error:
            conn.rollback()
            print("Quiz staging approval error:", error)
            send_tracked(chat_id, "❌ لم تكتمل العملية ولم يُعلَن اعتماد السؤال. حاول مرة أخرى.")
            return True

        next_row = conn.execute(
            "SELECT id FROM quiz_import_staging WHERE batch_id=? AND status='pending' ORDER BY id LIMIT 1",
            (batch_id,)
        ).fetchone()
        send_tracked(chat_id, note)
        if next_row:
            _quiz_show_import_review(chat_id, next_row[0], batch_id)
        else:
            ai_job = conn.execute(
                "SELECT 1 FROM quiz_ai_jobs WHERE job_id=?", (batch_id,)
            ).fetchone()
            if ai_job:
                _quiz_ai_show_job_summary(chat_id, batch_id)
            else:
                send_tracked(chat_id, "انتهت مراجعة مجموعة الاستيراد.", back_keyboard())
        return True
    if data.startswith("qimp_next:"):
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        batch_id = data.split(":",1)[1]
        row = conn.execute("SELECT id FROM quiz_import_staging WHERE batch_id=? AND status='pending' ORDER BY id LIMIT 1", (batch_id,)).fetchone()
        if row: _quiz_show_import_review(chat_id, row[0], batch_id)
        else: send_tracked(chat_id, "لا توجد أسئلة أخرى قيد المراجعة.", back_keyboard())
        return True
    if data.startswith("qimp_done:"):
        bot.answer_callback_query(call.id)
        if is_admin(user_id):
            batch_id = data.split(":",1)[1]
            conn.execute("UPDATE quiz_import_staging SET status='skipped' WHERE batch_id=? AND status='pending'", (batch_id,))
            conn.commit()
            if conn.execute("SELECT 1 FROM quiz_ai_jobs WHERE job_id=?", (batch_id,)).fetchone():
                _quiz_ai_show_job_summary(chat_id, batch_id)
            else:
                send_tracked(chat_id, "تم إنهاء مراجعة الاستيراد. الأسئلة غير المعتمدة لم تُضف إلى البنك.", back_keyboard())
        return True
    return False


# ==================================================
# PLATFORM TEXT HANDLER
# ==================================================

@bot.message_handler(
    func=lambda message: message.content_type == "text"
    and not (message.text or "").startswith("/")
)
def handle_platform_text(message):
    if message.chat.type != "private":
        return
    chat_id = message.chat.id
    user_id = message.from_user.id
    text = (message.text or "").strip()
    if not text:
        return

    if text == MAIN_MENU_BUTTON_TEXT:
        return_to_main_menu(chat_id, user_id)
        return
    if text == BACK_BUTTON_TEXT:
        go_back(chat_id, user_id)
        return

    if chat_id in quiz_fill_mode:
        attempt_id, qid = quiz_fill_mode.pop(chat_id)
        accepted = conn.execute("SELECT answer_text FROM quiz_accepted_answers WHERE question_id=?", (qid,)).fetchall()
        normalized = _quiz_normalize_answer(text)
        is_correct = any(normalized == _quiz_normalize_answer(row[0]) for row in accepted)
        _quiz_after_answer(chat_id, attempt_id, qid, text, is_correct)
        return

    ai_setup = quiz_ai_setup_state.get(chat_id)
    if ai_setup and (ai_setup.get("awaiting_text") or ai_setup.get("collecting_text")) and is_admin(user_id):
        current_text = ai_setup.get("direct_text", "")
        if len(current_text) + len(text) > 150000:
            bot.reply_to(message, "وصل النص إلى الحد الأقصى (150 ألف حرف). اضغط زر إنهاء إدخال النص للمتابعة.")
            return
        ai_setup["direct_text"] = (current_text + "\n\n" + text).strip()
        ai_setup["awaiting_text"] = False
        ai_setup["collecting_text"] = True
        keyboard = InlineKeyboardMarkup()
        keyboard.add(InlineKeyboardButton("✅ انتهيت من إرسال النص", callback_data="qaitext_done"))
        keyboard.add(InlineKeyboardButton("❌ إلغاء", callback_data="qadmin_ai"))
        bot.reply_to(message, f"✅ تم استلام النص ({len(ai_setup['direct_text'])} حرفاً). يمكنك إرسال جزء آخر، أو اضغط إنهاء عند اكتمال المحتوى.", reply_markup=keyboard)
        return

    if ai_setup and ai_setup.get("awaiting_count") and is_admin(user_id):
        raw_count = (message.text or "").strip()
        if raw_count.isdigit() and 1 <= int(raw_count) <= 100:
            ai_setup["awaiting_count"] = False
            selected = ai_setup.get("selected_ids") or ai_setup.get("available_ids", [])
            subject = ai_setup["subject"]
            direct_text = ai_setup.get("direct_text")
            quiz_ai_setup_state.pop(chat_id, None)
            if direct_text:
                _quiz_ai_start_generation_from_text(chat_id, subject, direct_text, int(raw_count))
            else:
                _quiz_ai_start_generation(chat_id, subject, selected, int(raw_count))
        else:
            bot.reply_to(message, "أرسل رقماً صحيحاً من 1 إلى 100، أو /quizcancel للإلغاء.")
        return

    if chat_id in quiz_admin_state:
        if _quiz_handle_admin_text(message):
            return

    if chat_id in search_mode:
        search_mode.pop(chat_id, None)
        perform_search(chat_id, user_id, text)
        return
    if chat_id in ai_mode:
        ai_mode.pop(chat_id, None)
        send_tracked(chat_id, "🤖 المساعد الذكي مؤجل حالياً. انتقل إلى قسم الاختبارات.", back_keyboard())
        return

    if _try_handle_table_request(message, text):
        return



# ==================================================
# 23. CALLBACK HANDLER
# ==================================================

@bot.callback_query_handler(func=lambda call: True)
def handle_callbacks(call):

    chat_id = call.message.chat.id
    user_id = call.from_user.id
    data = call.data

    try:

        if handle_quiz_callback(call):
            return

        if data.startswith("stage:"):
            stage = int(data.split(":")[1])
            if stage not in (1, 2, 3, 4):
                bot.answer_callback_query(call.id, "مرحلة غير صحيحة.", show_alert=True)
                return
            ensure_student(call.from_user)
            conn.execute("UPDATE students SET stage = ? WHERE user_id = ?", (stage, user_id))
            conn.commit()
            bot.answer_callback_query(call.id, "تم حفظ مرحلتك.")
            clean_messages(chat_id)
            show_main(chat_id, user_id)
            return

        if data == "search":
            bot.answer_callback_query(call.id)
            clean_messages(chat_id)
            begin_search(chat_id)
            return
        if data == "profile":
            bot.answer_callback_query(call.id)
            clean_messages(chat_id)
            show_profile(chat_id, user_id)
            return
        if data == "favorites":
            bot.answer_callback_query(call.id)
            clean_messages(chat_id)
            show_favorites(chat_id, user_id)
            return
        if data.startswith("file:"):
            bot.answer_callback_query(call.id)
            send_file_by_row_id(chat_id, int(data.split(":")[1]))
            return
        if data.startswith("fav:"):
            bot.answer_callback_query(call.id)
            toggle_favorite(chat_id, user_id, int(data.split(":")[1]))
            return
        if data == "ai":
            bot.answer_callback_query(call.id)
            send_tracked(chat_id, "🤖 تم تأجيل المساعد الذكي إلى مرحلة مستقبلية. يمكنك استخدام نظام الاختبارات التدريبي حالياً.", back_keyboard())
            return

        if data.startswith("ai_subject:") or data.startswith("ai_file:"):
            bot.answer_callback_query(call.id)
            send_tracked(chat_id, "🤖 المساعد الذكي مؤجل حالياً. استخدم اختبارات Hard Study Quiz.", back_keyboard())
            return

        if data == "set_schedule":
            bot.answer_callback_query(call.id)
            if not is_admin(user_id):
                return
            clean_messages(chat_id)
            start_schedule_upload(chat_id)
            return
        if data == "schedule":
            bot.answer_callback_query(call.id)
            clean_messages(chat_id)
            show_schedule(chat_id, user_id)
            return
        if data == "admin_dashboard":
            bot.answer_callback_query(call.id)
            if not is_admin(user_id):
                return
            clean_messages(chat_id)
            show_admin_dashboard(chat_id)
            return

        if data == "ai_admin":
            bot.answer_callback_query(call.id)
            if not is_admin(user_id):
                return
            clean_messages(chat_id)
            send_tracked(chat_id, ai_admin_summary(), back_keyboard())
            return

        if data == "main_menu":

            bot.answer_callback_query(call.id)
            _quiz_clear_chat_state(chat_id)
            clean_messages(chat_id)

            add_mode.pop(chat_id, None)
            selected_files.pop(chat_id, None)
            delete_ui_message.pop(chat_id, None)
            ai_mode.pop(chat_id, None)
            ai_context.pop(chat_id, None)
            ai_history.pop(chat_id, None)

            show_main(chat_id, user_id)

            return

        if data == "back":

            bot.answer_callback_query(call.id)

            go_back(chat_id, user_id)

            return

        if data == "subjects":

            bot.answer_callback_query(call.id)

            clean_messages(chat_id)

            current_screen[chat_id] = "subjects"

            send_tracked(
                chat_id,
                "📚 مكتبة المحاضرات\n\nاختر المادة:",
                subjects_keyboard("subject")
            )

            return

        admin_actions = (
            "add_subjects",
            "delete_subjects",
            "set_schedule"
        )

        admin_prefixes = (
            "add:",
            "delete:",
            "delpage:",
            "toggle:",
            "bulkdel:"
        )

        if data in admin_actions or data.startswith(admin_prefixes):

            if not is_admin(user_id):

                bot.answer_callback_query(
                    call.id,
                    "⛔ هذه العملية للمسؤول فقط.",
                    show_alert=True
                )

                return

        bot.answer_callback_query(call.id)

        if data.startswith("subject:"):

            index = int(data.split(":")[1])

            if not 0 <= index < len(SUBJECTS):
                return

            clean_messages(chat_id)

            send_subject_files(chat_id, index)

            return

        if data == "add_subjects":

            clean_messages(chat_id)

            show_add_subjects(chat_id)

            return

        if data.startswith("add:"):

            index = int(data.split(":")[1])

            if not 0 <= index < len(SUBJECTS):
                return

            clean_messages(chat_id)

            start_adding(chat_id, index)

            return

        if data == "delete_subjects":

            clean_messages(chat_id)

            show_delete_subjects(chat_id)

            return

        if data.startswith("delete:"):

            index = int(data.split(":")[1])
            delete_ui_message.pop(chat_id, None)

            if not 0 <= index < len(SUBJECTS):
                return

            selected_files.pop(chat_id, None)

            clean_messages(chat_id)

            show_delete_files(chat_id, index)

            return

        if data.startswith("delpage:"):

            _, index, page = data.split(":")

            show_delete_files(
                chat_id,
                int(index),
                int(page)
            )

            return

        if data.startswith("toggle:"):

            _, file_id, index, page = data.split(":")

            toggle_file(
                chat_id,
                int(file_id),
                int(index),
                int(page)
            )

            return

        if data.startswith("bulkdel:"):

            _, index, page = data.split(":")

            execute_bulk_delete(
                chat_id,
                int(index),
                int(page)
            )

            return

    except Exception as error:

        print("Callback error:", error)

        try:

            bot.answer_callback_query(
                call.id,
                "⚠️ حدث خطأ أثناء تنفيذ العملية.",
                show_alert=True
            )

        except Exception:
            pass

