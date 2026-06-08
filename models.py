# text/x-python (models.py)
from sqlalchemy import Column, Integer, String, Float, ForeignKey, UniqueConstraint, Boolean
from sqlalchemy.orm import relationship
from database import Base


class Student(Base):
    __tablename__ = "students"

    id           = Column(Integer, primary_key=True, index=True)
    firebase_uid = Column(String, unique=True, nullable=False, index=True)
    name         = Column(String, nullable=False)
    gpa          = Column(Float, nullable=False)
    current_year = Column(Integer, nullable=False)
    current_term = Column(Integer, nullable=False)
    password     = Column(String, nullable=False, default="123456")
    role         = Column(String, nullable=False, default="student")
    warnings     = Column(Integer, nullable=False, default=0)
    is_suspended = Column(String, nullable=False, default="active")

    history       = relationship("StudentHistory", back_populates="student")
    registrations = relationship("Registration", back_populates="student")


class Course(Base):
    __tablename__ = "courses"

    code              = Column(String, primary_key=True, index=True)
    name              = Column(String, nullable=False)
    credit_hours      = Column(Integer, nullable=False)
    target_year       = Column(Integer, nullable=False)
    target_term       = Column(Integer, nullable=False)
    prerequisite_code = Column(String, ForeignKey("courses.code"), nullable=True)
    doctor_uid        = Column(String, nullable=True)
    is_elective       = Column(Boolean, nullable=False, default=False)  # ← الحقل الجديد للمواد الاختيارية

    prerequisite = relationship("Course", remote_side=[code])


class StudentHistory(Base):
    __tablename__ = "student_history"

    id          = Column(Integer, primary_key=True, index=True)
    student_id  = Column(Integer, ForeignKey("students.id"), nullable=False)
    course_code = Column(String, ForeignKey("courses.code"), nullable=False)
    status      = Column(String, nullable=False)
    grade       = Column(String, nullable=True)

    __table_args__ = (UniqueConstraint("student_id", "course_code", name="uq_student_course"),)

    student = relationship("Student", back_populates="history")
    course  = relationship("Course")


class Registration(Base):
    __tablename__ = "registrations"

    id            = Column(Integer, primary_key=True, index=True)
    student_id    = Column(Integer, ForeignKey("students.id"), nullable=False)
    course_code   = Column(String, ForeignKey("courses.code"), nullable=False)
    academic_year = Column(Integer, nullable=False)
    term          = Column(Integer, nullable=False)

    student = relationship("Student", back_populates="registrations")
    course  = relationship("Course")