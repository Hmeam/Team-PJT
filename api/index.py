import os
import sys

# 프로젝트 루트 디렉토리를 파이썬 모듈 검색 경로에 추가
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import app
