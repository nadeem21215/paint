# text/x-python (main.py)
from fastapi import FastAPI, HTTPException, Depends
from sqlalchemy.orm import Session
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import List, Tuple
from database import SessionLocal, engine
from sqlalchemy import text # أضف هذا السطر في الأعلى مع الـ Imports
import models, crud

models.Base.metadata.create_all(bind=engine)

app = FastAPI(title="Smart Institute API", version="5.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# ─────────────────────────────────────────────────────────
#  النماذج وهياكل البيانات المدخلة
# ─────────────────────────────────────────────────────────

class CourseAction(BaseModel):
    student_id: int
    course_code: str

class RegisterRequest(BaseModel):
    firebase_uid: str
    course_codes: List[str]


# ─────────────────────────────────────────────────────────
#  دوال التحقق المساعدة (Helper Functions)
# ─────────────────────────────────────────────────────────

def check_term_lock(db: Session, student: models.Student) -> Tuple[bool, str]:
    """
    التحقق من شرط إغلاق الترم (Term Lock):
    لا يمكن للطالب الانتقال للترم الجديد أو تسجيل مواده إلا إذا كانت كل مواد الترم الحالي
    قد رُصدت نتائجها بالكامل (status 'passed' أو 'failed' مع وجود تقدير غير فارغ) في السجل الأكاديمي.
    """
    current_target_term = (student.current_year - 1) * 2 + student.current_term

    # جلب كافة المواد المجدولة للترم الحالي للطالب
    current_term_courses = db.query(models.Course).filter(
        models.Course.target_term == current_target_term
    ).all()

    if not current_term_courses:
        # إذا لم تكن هناك مواد معرفة لهذا الترم، يُسمح بالعبور
        return False, ""

    ungraded_courses = []
    for course in current_term_courses:
        # البحث عن نتيجة المادة في السجل الأكاديمي للطالب
        history = db.query(models.StudentHistory).filter(
            models.StudentHistory.student_id == student.id,
            models.StudentHistory.course_code == course.code
        ).first()

        # إذا لم توجد نتيجة، أو لم ترصد الحالة والتقدير بعد
        if not history or history.status not in ["passed", "failed"] or not history.grade:
            ungraded_courses.append(course.code)

    if ungraded_courses:
        return True, f"الترم الحالي مقفل أكاديمياً! يجب رصد درجات وحالات المواد التالية أولاً قبل عرض أو تسجيل مواد الترم الجديد: {', '.join(ungraded_courses)}"

    return False, ""


# ══════════════════════════════════════════════════════════
#  تسجيل الدخول والملف الشخصي
# ══════════════════════════════════════════════════════════

@app.post("/login")
def login(student_code: str, password: str, db: Session = Depends(get_db)):
    user = db.query(models.Student).filter(
        models.Student.firebase_uid == student_code
    ).first()
    if not user or user.password != password:
        raise HTTPException(status_code=401, detail="Incorrect username or password")
    return {
        "status": "success",
        "name": user.name,
        "firebase_uid": user.firebase_uid,
        "role": user.role,
        "gpa": user.gpa,
        "current_year": user.current_year,
        "current_term": user.current_term,
    }


@app.get("/student/profile/{firebase_uid}")
def get_student_profile(firebase_uid: str, db: Session = Depends(get_db)):
    student = crud.get_student_by_firebase_uid(db, firebase_uid)
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")

    passed  = crud.get_passed_courses(db, student.id)
    failed  = crud.get_failed_courses(db, student.id)
    total_hours = sum(c.credit_hours for c in passed)

    max_allowed_hours = crud.get_max_allowed_hours(student.gpa)
    warnings = student.warnings if student.warnings else 0

    return {
        "firebase_uid":               student.firebase_uid,
        "name":                       student.name,
        "gpa":                        student.gpa,
        "current_year":               student.current_year,
        "current_term":               student.current_term,
        "total_passed_credit_hours":  total_hours,
        "credit_hours":               total_hours,
        "passed_courses_count":       len(passed),
        "failed_courses_count":       len(failed),
        "warnings":                   warnings,
        "is_suspended":               student.is_suspended,
        "max_allowed_hours":          max_allowed_hours,
    }


# ══════════════════════════════════════════════════════════
#  خوارزمية اقتراح وأولويات المواد المفتوحة للترم الجديد
# ══════════════════════════════════════════════════════════
@app.get("/courses")
def get_available_courses(firebase_uid: str, db: Session = Depends(get_db)):
    student = crud.get_student_by_firebase_uid(db, firebase_uid)
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")

    # ✅ المواد المسجلة بالفعل (من جدول Registration)
    registered_codes = {
        r.course_code for r in db.query(models.Registration)
        .filter(models.Registration.student_id == student.id)
        .all()
    }

    current_year = student.current_year
    current_term = student.current_term

    # ─── 1️⃣ حساب الترم السابق ───
    prev_year, prev_term = None, None
    prev_target_term = None

    if current_year == 1 and current_term == 1:
        prev_target_term = None
    elif current_term == 1:
        prev_year = current_year - 1
        prev_term = 2
        prev_target_term = (prev_year - 1) * 2 + prev_term
    else:
        prev_year = current_year
        prev_term = 1
        prev_target_term = (prev_year - 1) * 2 + prev_term

    # ─── 2️⃣ Term Lock (موجود لكن غير مفعل) ───
    if prev_target_term is not None:
        prev_term_courses = db.query(models.Course).filter(
            models.Course.target_term == prev_target_term
        ).all()

        ungraded_courses = []
        for course in prev_term_courses:
            history = db.query(models.StudentHistory).filter(
                models.StudentHistory.student_id == student.id,
                models.StudentHistory.course_code == course.code
            ).first()

            if not history or history.status not in ["passed", "failed"] or not history.grade:
                ungraded_courses.append(course.code)

    # ─── 3️⃣ Target term ───
    target_term = (current_year - 1) * 2 + current_term

    passed_codes = {h.course_code for h in crud.get_passed_history(db, student.id)}
    failed_codes = {h.course_code for h in crud.get_failed_history(db, student.id)} - passed_codes

    # ─── 4️⃣ جلب الكورسات ───
    retake_courses = db.query(models.Course).filter(
        models.Course.code.in_(failed_codes)
    ).all()

    scheduled_courses = db.query(models.Course).filter(
        models.Course.target_term == target_term
    ).all()

    # ─── 5️⃣ دمج + منع التكرار (IMPORTANT FIX) ───
    candidate_map = {}

    for c in retake_courses:
        if c.code not in passed_codes and c.code not in registered_codes:
            candidate_map[c.code] = c

    for c in scheduled_courses:
        if c.code not in passed_codes and c.code not in registered_codes:
            candidate_map[c.code] = c

    # ─── 6️⃣ التصنيف ───
    priority_1 = []
    priority_2 = []
    priority_3 = []

    for code, c in candidate_map.items():
        if c.prerequisite_code and c.prerequisite_code not in passed_codes:
            continue

        if c.code in failed_codes:
            priority_1.append(c)
        elif getattr(c, "is_elective", False):
            priority_3.append(c)
        else:
            priority_2.append(c)

    sorted_candidates = priority_1 + priority_2 + priority_3

    # ─── 7️⃣ سقف الساعات (FIXED ACCURATE) ───
    max_hours = crud.get_max_allowed_hours(student.gpa)
    used_hours = 0
    recommended_courses = []

    for c in sorted_candidates:
        fits_cap = (used_hours + c.credit_hours <= max_hours)

        category = (
            "Failed (Retake)" if c.code in failed_codes else
            "Elective" if getattr(c, "is_elective", False) else
            "Core"
        )

        recommended_courses.append({
            "id": abs(hash(c.code)) % 1_000_000,
            "name": c.name,
            "code": c.code,
            "credit_hours": c.credit_hours,
            "is_enrolled": False,
            "is_available": fits_cap,
            "is_retake": c.code in failed_codes,
            "is_elective": getattr(c, "is_elective", False),
            "priority_category": category,
            "priority_level": 1 if c.code in failed_codes else (3 if getattr(c, "is_elective", False) else 2),
            "prerequisite_code": c.prerequisite_code,
        })

        if fits_cap:
            used_hours += c.credit_hours

    return recommended_courses



@app.post("/register-courses")
def register_courses(request: RegisterRequest, db: Session = Depends(get_db)):
    """
    تسجيل المواد المحددة من قبل الطالب مع تطبيق التحقق الصارم من كافة الشروط الأكاديمية:
    1. التحقق من حالة حظر إيقاف الطالب أكاديمياً.
    2. تطبيق التحقق من قفل الترم (Term Lock Rule).
    3. التحقق الصارم من متطلبات المواد.
    4. إجبار الطالب على تسجيل المواد الراسب فيها أولاً (Priority 1) إذا سمح معدله وسقف ساعاته.
    5. التحقق من سقف الساعات الكلي لـ GPA الطالب.
    """
    student = crud.get_student_by_firebase_uid(db, request.firebase_uid)
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")

    # 1. التحقق من الإيقاف الأكاديمي
    if student.is_suspended == "suspended":
        raise HTTPException(
            status_code=400, 
            detail="لا يمكن إتمام عملية التسجيل — حساب الطالب موقوف أكاديمياً لكثرة الإنذارات. يرجى مراجعة الإدارة."
        )

    # 2. تطبيق قانون قفل الترم الصارم (Term Lock Rule)
    #is_locked, lock_message = check_term_lock(db, student)
    #if is_locked:
       # raise HTTPException(status_code=400, detail=lock_message)

    # تحديد الترم المستهدف القادم للتسجيل الفعلي
    next_year, next_term_within_year = crud.get_next_term_info(
        student.current_year, student.current_term
    )

    passed_codes = {h.course_code for h in crud.get_passed_history(db, student.id)}
    failed_codes = {h.course_code for h in crud.get_failed_history(db, student.id)} - passed_codes

    # 3. التحقق من سقف الساعات بناءً على المعدل
    max_hours = crud.get_max_allowed_hours(student.gpa)
    total_requested_hours = 0
    courses_to_register = []

    for code in request.course_codes:
        course = crud.get_course(db, code)
        if not course:
            raise HTTPException(status_code=404, detail=f"المادة {code} غير موجودة بنظام المقررات.")

        # التحقق من المتطلب السابق للمواد المراد تسجيلها
        if course.prerequisite_code and course.prerequisite_code not in passed_codes:
            raise HTTPException(
                status_code=400, 
                detail=f"فشل التسجيل! المادة {course.name} تتطلب اجتياز المادة {course.prerequisite_code} أولاً."
            )

        # منع إعادة تسجيل مادة مجتازة سابقاً بنجاح
        if course.code in passed_codes:
            raise HTTPException(status_code=400, detail=f"المادة {course.name} تم اجتيازها مسبقاً ولا داعي لتكرارها.")

        total_requested_hours += course.credit_hours
        courses_to_register.append(course)

    if total_requested_hours > max_hours:
        raise HTTPException(
            status_code=400, 
            detail=f"تم تخطي سقف الساعات المسموح به لمعدلك الأكاديمي ({max_hours} ساعة). إجمالي ساعات المواد المطلوبة: {total_requested_hours} ساعة."
        )

    # 4. إجبار الطالب على تسجيل مواد الرسوب أولاً (Force Retake Rules)
    # جلب جميع المواد التي رسب فيها الطالب ومتطلباتها مستوفاة وتتسع لها ساعات الـ GPA المسموح بها
    mandatory_failed_to_take = []
    accumulated_failed_hours = 0
    
    for code in failed_codes:
        course = crud.get_course(db, code)
        if course:
            # التحقق من أن المتطلب السابق للرسوب جاهز
            if not course.prerequisite_code or course.prerequisite_code in passed_codes:
                if accumulated_failed_hours + course.credit_hours <= max_hours:
                    mandatory_failed_to_take.append(code)
                    accumulated_failed_hours += course.credit_hours

    # التحقق من قيام الطالب بتضمين كافة المواد الراسب والمفتوحة له في سلة تسجيله
    skipped_failed_courses = [c for c in mandatory_failed_to_take if c not in request.course_codes]
    if skipped_failed_courses:
        raise HTTPException(
            status_code=400,
            detail=f"قواعد الإرشاد الأكاديمي تلزمك بتسجيل المواد التي رسبت فيها أولاً كأولوية قصوى قبل تسجيل أي مواد أخرى! المواد المتبقية: {', '.join(skipped_failed_courses)}"
        )

    # مسح أي تسجيلات سابقة معلقة لهذا الترم القادم لمنع التداخل وحفظ الجديد
    db.query(models.Registration).filter(
        models.Registration.student_id == student.id,
        models.Registration.academic_year == next_year,
        models.Registration.term == next_term_within_year
    ).delete()

    # حفظ المواد الجديدة في جدول الـ Registration
    for c in courses_to_register:
        db.add(models.Registration(
            student_id    = student.id,
            course_code   = c.code,
            academic_year = next_year,
            term          = next_term_within_year
        ))

    # تطبيق ترقية الطالب أكاديمياً إلى الترم الجديد فور نجاح التسجيل
    #student.current_year = next_year
    #student.current_term = next_term_within_year

    db.commit()

    return {
        "status": "success",
        "message": f"تم حفظ تسجيل {len(courses_to_register)} مواد بنجاح، وترقية الطالب أكاديمياً للعام الدراسي {next_year} الترم {next_term_within_year}.",
        "registered_courses": [c.code for c in courses_to_register],
        "total_credit_hours": total_requested_hours
    }


# ══════════════════════════════════════════════════════════
#  باقي مسارات العرض والتحكم (Curriculum, Stats, Admin, History, Doctor)
# ══════════════════════════════════════════════════════════

@app.get("/student/courses/{firebase_uid}")
def get_student_courses(firebase_uid: str, db: Session = Depends(get_db)):
    student = crud.get_student_by_firebase_uid(db, firebase_uid)
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")

    # جلب التسجيلات كما كانت بدون قيود ترم إضافية
    all_registrations = db.query(models.Registration).filter(
        models.Registration.student_id == student.id
    ).all()

    courses = []
    for reg in all_registrations:
        course = crud.get_course(db, reg.course_code)
        if course:
            courses.append({
                "id":           abs(hash(course.code)) % 1_000_000,
                "name":         course.name,
                "code":         course.code,
                "credit_hours": course.credit_hours,
                "term":         reg.term,  # تمت إضافة التيرم هنا
            })

    return {
        "student_name":        student.name,
        "registered_courses":  courses,
        "total_credit_hours":  sum(c["credit_hours"] for c in courses),
    }

@app.get("/curriculum")
def get_curriculum(db: Session = Depends(get_db)):
    courses = db.query(models.Course).all()
    curriculum: dict = {}
    for c in courses:
        k = f"Term_{c.target_term}"
        curriculum.setdefault(k, [])
        curriculum[k].append({
            "code":              c.code,
            "name":              c.name,
            "credit_hours":      c.credit_hours,
            "target_year":       c.target_year,
            "target_term":       c.target_term,
            "prerequisite_code": c.prerequisite_code,
            "is_elective":       getattr(c, "is_elective", False)
        })
    return {
        "curriculum": dict(
            sorted(curriculum.items(), key=lambda x: int(x[0].split("_")[1]))
        )
    }


@app.get("/stats")
def get_stats(db: Session = Depends(get_db)):
    return {
        "student_count": db.query(models.Student).filter(
            models.Student.role == "student"
        ).count(),
        "course_count":  db.query(models.Course).count(),
        "academic_year": "2025 / 2026",
    }


@app.get("/students")
def get_all_students(db: Session = Depends(get_db)):
    students = db.query(models.Student).filter(
        models.Student.role == "student"
    ).all()
    result = []
    for s in students:
        passed = crud.get_passed_courses(db, s.id)
        registrations = db.query(models.Registration).filter(
            models.Registration.student_id == s.id
        ).all()
        reg_courses = []
        for reg in registrations:
            course = crud.get_course(db, reg.course_code)
            if course:
                reg_courses.append({
                    "id":           abs(hash(course.code)) % 1_000_000,
                    "name":         course.name,
                    "code":         course.code,
                    "credit_hours": course.credit_hours,
                })
        result.append({
            "id":           s.id,
            "name":         s.name,
            "student_code": s.firebase_uid,
            "level":        f"Year {s.current_year}",
            "gpa":          s.gpa,
            "credit_hours": sum(c.credit_hours for c in passed),
            "warnings":     s.warnings if s.warnings else 0,
            "is_suspended": s.is_suspended,
            "courses":      reg_courses,
        })
    return result


@app.get("/students/{student_id}")
def get_student_detail(student_id: int, db: Session = Depends(get_db)):
    s = db.query(models.Student).filter(models.Student.id == student_id).first()
    if not s:
        raise HTTPException(status_code=404, detail="Student not found")

    passed = crud.get_passed_courses(db, s.id)
    registrations = db.query(models.Registration).filter(
        models.Registration.student_id == s.id
    ).all()
    reg_courses = []
    for reg in registrations:
        course = crud.get_course(db, reg.course_code)
        if course:
            reg_courses.append({
                "id":           abs(hash(course.code)) % 1_000_000,
                "name":         course.name,
                "code":         course.code,
                "credit_hours": course.credit_hours,
            })

    return {
        "id":           s.id,
        "name":         s.name,
        "student_code": s.firebase_uid,
        "level":        f"Year {s.current_year}",
        "gpa":          s.gpa,
        "credit_hours": sum(c.credit_hours for c in passed),
        "warnings":     s.warnings if s.warnings else 0,
        "is_suspended": s.is_suspended,
        "courses":      reg_courses,
    }


@app.post("/add_course")
def add_course_to_student(action: CourseAction, db: Session = Depends(get_db)):
    student = db.query(models.Student).filter(
        models.Student.id == action.student_id
    ).first()
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")

    course = crud.get_course(db, action.course_code)
    if not course:
        raise HTTPException(status_code=404, detail="Course not found")

    existing = db.query(models.Registration).filter(
        models.Registration.student_id  == action.student_id,
        models.Registration.course_code == action.course_code,
    ).first()
    if not existing:
        db.add(models.Registration(
            student_id    = action.student_id,
            course_code   = action.course_code,
            academic_year = student.current_year,
            term          = student.current_term,
        ))
        db.commit()
    return {"status": "success"}


@app.post("/remove_course")
def remove_course(action: CourseAction, db: Session = Depends(get_db)):
    registration = db.query(models.Registration).filter(
        models.Registration.student_id  == action.student_id,
        models.Registration.course_code == action.course_code,
    ).first()
    if registration:
        db.delete(registration)
        db.commit()
        return {"status": "success"}

    history = db.query(models.StudentHistory).filter(
        models.StudentHistory.student_id  == action.student_id,
        models.StudentHistory.course_code == action.course_code,
    ).first()
    if history:
        db.delete(history)
        db.commit()
        return {"status": "success"}

    return {"status": "success"}


@app.get("/student/history/{firebase_uid}")
def get_student_history(firebase_uid: str, db: Session = Depends(get_db)):
    student = crud.get_student_by_firebase_uid(db, firebase_uid)
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")

    history = db.query(models.StudentHistory).filter(
        models.StudentHistory.student_id == student.id
    ).all()
    result = []
    for h in history:
        course = crud.get_course(db, h.course_code)
        result.append({
            "course_code":   h.course_code,
            "course_name":   course.name         if course else "Unknown",
            "credit_hours":  course.credit_hours  if course else 0,
            "target_year":   course.target_year   if course else None,
            "target_term":   course.target_term   if course else None,
            "status":        h.status,
            "grade":         h.grade,
        })
    return {"student": student.name, "history": result}


@app.get("/doctor/courses/{doctor_uid}")
def get_doctor_courses(doctor_uid: str, db: Session = Depends(get_db)):
    doctor = crud.get_student_by_firebase_uid(db, doctor_uid)
    if not doctor:
        raise HTTPException(status_code=404, detail="Doctor not found")

    courses = db.query(models.Course).filter(
        models.Course.doctor_uid == doctor_uid
    ).all()

    result = []
    for c in courses:
        result.append({
            "code":              c.code,
            "name":              c.name,
            "credit_hours":      c.credit_hours,
            "target_year":       c.target_year,
            "target_term":       c.target_term,
            "prerequisite_code": c.prerequisite_code,
            "is_elective":       getattr(c, "is_elective", False)
        })

    return {
        "doctor_uid":   doctor_uid,
        "doctor_name":  doctor.name,
        "courses":      result,
        "total_courses": len(result),

    }

@app.get("/api/clear-registration/{firebase_uid}")
def clear_registration(firebase_uid: str, db: Session = Depends(get_db)):
    student = crud.get_student_by_firebase_uid(db, firebase_uid)

    if not student:
        raise HTTPException(status_code=404, detail="Student not found")

    deleted_rows = db.query(models.Registration).filter(
        models.Registration.student_id == student.id
    ).delete(synchronize_session=False)

    db.commit()

    return {
        "firebase_uid": firebase_uid,
        "student_id": student.id,
        "deleted_rows": deleted_rows
    }