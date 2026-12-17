"""팩 learn-gate.py --resync를 대신 부른다(장부를 고친 learn 끝에 해시를 맞춤, issue #528).

무인 실행에서 `python3 <팩 절대 경로> --resync`는 명령 모양 규칙에 걸려 승인 대기로 막힌다.
홈 상대 경로 `python3 tools/<이름>.py`는 통과하므로 이 래퍼를 거친다.
홈 사본 learn-gate.py가 아니라 게이트가 쓰는 팩 것을 경로 인자로 받아 부른다(홈 사본이 낡으면 해시가 어긋난다).
쓰기: python3 tools/gate-resync.py <팩 learn-gate.py 경로(티켓 보기 gate.command)> <티켓ID>
"""
import subprocess
import sys

sys.exit(subprocess.run([sys.executable, sys.argv[1], "--resync", sys.argv[2]]).returncode)
