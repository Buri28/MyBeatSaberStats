"""ScoreSaber スコア取得の手動確認スクリプト。"""

import sys
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from mybeatsaberstats.collector.scoresaber import _get_scoresaber_player_scores  # noqa: E402


def main() -> None:
    session = requests.Session()
    try:
        scores = _get_scoresaber_player_scores("3117609721598571", session)
    finally:
        session.close()
    print("len", len(scores))
    if scores:
        print(list(scores[0].keys()))


if __name__ == "__main__":
    main()
