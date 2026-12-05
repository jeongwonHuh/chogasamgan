#!/usr/bin/env python3
"""공개용 화면을 만든다: chogasamgan.html → public/index.html
앱(chogasamgan.html)을 고친 뒤, 공개 사이트에 반영하기 전에 한 번 실행하세요:
    python3 make_public.py
"""
import os
import shutil

BASE = os.path.dirname(os.path.abspath(__file__))
os.makedirs(os.path.join(BASE, "public"), exist_ok=True)
shutil.copyfile(os.path.join(BASE, "chogasamgan.html"), os.path.join(BASE, "public", "index.html"))
print("public/index.html 갱신 완료")
