# myapp/services/my_function.py
from flask import current_app
from .memory_service import save_chapter_memory_by_uuid

class MyFunction:
    def save_chapter_memory(self, user_uuid, course_id, lesson_id, subchapter_title, mem_list, score, is_rebuttal):
        current_app.logger.debug("save_chapter_memory %s %s %s", user_uuid, course_id, lesson_id)
        save_chapter_memory_by_uuid(
            user_uuid, course_id, lesson_id, subchapter_title, mem_list, score, is_rebuttal
        )
