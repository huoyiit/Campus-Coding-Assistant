# myapp/services/memory_service.py
import os, json
from flask import current_app

def save_chapter_memory_by_uuid(
    user_uuid: str,
    course_id: str,
    lesson_id: str,
    subchapter_title: str,
    mem_list,
    score,
    is_rebuttal: bool,
):
    uuid2username = current_app.extensions["uuid2username"]
    user_map = current_app.extensions["user_uuid2UserClass"]  # 可复用缓存
    users_list = current_app.extensions["users_list"]

    username = uuid2username[user_uuid]
    # 若内存里已有用户对象就直接用；否则从 JSON 载入
    user_obj = user_map.get(user_uuid) or users_list.get_user_by_name(
        username
    )
    user_map[user_uuid] = user_obj

    user_obj.save_chapter_memory(
        course_id, lesson_id, subchapter_title, mem_list, score, is_rebuttal
    )
