#!/usr/bin/env python3
"""신생아 돌봄 일정을 아이폰 캘린더용 .ics 파일로 만든다.

혼자 아기를 보는 기간(조리원 퇴소 직후)을 기준으로 수유·목욕·집안일·
아빠 자신을 챙기는 일정과 한국 행정 마감일을 함께 넣는다.

표준 라이브러리만 쓴다. 사용법은 README.md 참고.
"""

from __future__ import annotations

import argparse
import hashlib
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

TZID = "Asia/Seoul"
PRODID = "-//kimhansu//baby-care-schedule//KO"


# ---------------------------------------------------------------------------
# ICS 직렬화
# ---------------------------------------------------------------------------

def escape(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\n", "\\n")
    )


def fold(line: str) -> str:
    """RFC 5545 줄 접기. 75옥텟 기준이라 UTF-8 다바이트 문자를 쪼개면 안 된다."""
    raw = line.encode("utf-8")
    if len(raw) <= 75:
        return line

    parts: list[str] = []
    pos = 0
    first = True
    while pos < len(raw):
        budget = 75 if first else 74  # 이어지는 줄은 맨 앞 공백 한 칸을 쓴다
        end = min(pos + budget, len(raw))
        while end > pos + 1 and end < len(raw) and (raw[end] & 0xC0) == 0x80:
            end -= 1  # 문자 중간에서 끊기지 않게 뒤로 물린다
        parts.append(raw[pos:end].decode("utf-8"))
        pos = end
        first = False
    return "\r\n ".join(parts)


def uid(seed: str) -> str:
    return hashlib.sha1(seed.encode("utf-8")).hexdigest()[:20] + "@kimhansu.baby"


def stamp(dt: datetime) -> str:
    return dt.strftime("%Y%m%dT%H%M%S")


# ---------------------------------------------------------------------------
# 일정 정의
# ---------------------------------------------------------------------------

@dataclass
class Event:
    summary: str
    start: datetime
    minutes: int
    description: str = ""
    rrule: str | None = None
    alarms: list[int] = field(default_factory=lambda: [0])  # 분 단위, 음수는 사전 알림
    busy: bool = True

    def to_ics(self, created: datetime) -> list[str]:
        seed = f"{self.summary}|{self.start.isoformat()}|{self.rrule}"
        lines = [
            "BEGIN:VEVENT",
            f"UID:{uid(seed)}",
            f"DTSTAMP:{stamp(created)}Z",
            f"DTSTART;TZID={TZID}:{stamp(self.start)}",
            f"DTEND;TZID={TZID}:{stamp(self.start + timedelta(minutes=self.minutes))}",
            f"SUMMARY:{escape(self.summary)}",
        ]
        if self.description:
            lines.append(f"DESCRIPTION:{escape(self.description)}")
        if self.rrule:
            lines.append(f"RRULE:{self.rrule}")
        lines.append("TRANSP:" + ("OPAQUE" if self.busy else "TRANSPARENT"))
        for offset in self.alarms:
            sign = "-" if offset < 0 else ""
            lines += [
                "BEGIN:VALARM",
                "ACTION:DISPLAY",
                f"DESCRIPTION:{escape(self.summary)}",
                f"TRIGGER:{sign}PT{abs(offset)}M",
                "END:VALARM",
            ]
        lines.append("END:VEVENT")
        return lines


def feed_times(first: time, interval_hours: int) -> list[time]:
    """첫 수유 시각부터 간격을 두고 하루를 채운다."""
    times = []
    cursor = datetime.combine(date(2000, 1, 1), first)
    limit = cursor + timedelta(days=1)
    while cursor < limit:
        times.append(cursor.time())
        cursor += timedelta(hours=interval_hours)
    return times


def daily(
    events: list[Event],
    summary: str,
    at: time,
    minutes: int,
    home: date,
    home_time: time,
    until: date,
    description: str = "",
    alarms: list[int] | None = None,
    busy: bool = True,
) -> None:
    """매일 반복 일정 하나를 추가한다.

    집에 도착하는 시각보다 이른 일정은 이미 지나간 뒤라 다음 날부터 건다.
    """
    start_day = home if at >= home_time else home + timedelta(days=1)
    events.append(
        Event(
            summary=summary,
            start=datetime.combine(start_day, at),
            minutes=minutes,
            description=description,
            rrule=f"FREQ=DAILY;UNTIL={until.strftime('%Y%m%d')}T235959Z",
            alarms=[0] if alarms is None else alarms,
            busy=busy,
        )
    )


def once(
    events: list[Event],
    summary: str,
    day: date,
    at: time,
    minutes: int,
    description: str = "",
    alarms: list[int] | None = None,
) -> None:
    events.append(
        Event(
            summary=summary,
            start=datetime.combine(day, at),
            minutes=minutes,
            description=description,
            alarms=[0] if alarms is None else alarms,
        )
    )


def build(args: argparse.Namespace) -> list[Event]:
    birth = datetime.strptime(args.birth, "%Y-%m-%d").date()
    home = (
        datetime.strptime(args.home, "%Y-%m-%d").date()
        if args.home
        else birth + timedelta(days=args.center_days)
    )
    home_time = datetime.strptime(args.home_time, "%H:%M").time()
    first = datetime.strptime(args.first_feed, "%H:%M").time()
    until = home + timedelta(weeks=args.weeks)

    events: list[Event] = []

    # --- 수유 -------------------------------------------------------------
    amount = (
        "수유량 기준(분유): 생후 2~4주 60~90ml, 4~8주 90~120ml.\n"
        "아기가 배고파하는 신호(입 오물거림, 손 빨기)가 먼저면 시간표보다 신호를 따른다.\n"
        "순서: 기저귀 확인 → 수유 → 트림 10~15분(세워 안기) → 기저귀 재확인 → 기록."
    )
    for index, at in enumerate(feed_times(first, args.interval), start=1):
        night = at.hour < 6 or at.hour >= 22
        label = f"수유 {index}회차" + (" (야간)" if night else "")
        note = amount
        if night:
            note += "\n야간은 불을 최소한만 켜고 말을 걸지 않는다. 밤낮 구분을 익히는 데 도움이 된다."
        daily(
            events,
            label,
            at,
            args.feed_minutes,
            home,
            home_time,
            until,
            note,
            alarms=[-5, 0],
        )

    # --- 아기 돌봄 --------------------------------------------------------
    daily(
        events,
        "목욕 + 배꼽 소독",
        time(19, 30),
        30,
        home,
        home_time,
        until,
        "물 온도 37~38도, 방 온도 24도 이상. 5분 안에 끝낸다.\n"
        "배꼽은 떨어지고 진물이 마를 때까지 소독하고, 기저귀를 배꼽 아래로 접어 내린다.\n"
        "목욕 뒤 바로 수유하면 잠드는 데 도움이 된다.",
        alarms=[-10],
    )
    daily(
        events,
        "젖병 세척 · 소독",
        time(10, 0),
        20,
        home,
        home_time,
        until,
        "쓴 젖병을 모아 한 번에 처리한다. 다음 차수에 쓸 젖병이 항상 두 개 이상 남아 있게 유지.",
    )
    daily(events, "젖병 세척 · 소독", time(22, 0), 20, home, home_time, until,
          "야간 수유 두 번에 쓸 젖병을 미리 준비해 둔다.")
    daily(
        events,
        "집안 리셋 (빨래 · 정리)",
        time(10, 30),
        30,
        home,
        home_time,
        until,
        "아기 옷·손수건은 따로, 아기 세제로. 기저귀·물티슈·분유 잔량을 눈으로 확인한다.",
    )

    # --- 아빠 챙기기 ------------------------------------------------------
    meal_note = "거르면 다음 야간에 무너진다. 10분이라도 앉아서 먹는다."
    for at in (time(7, 0), time(12, 30), time(19, 0)):
        daily(events, "아빠 식사", at, 20, home, home_time, until, meal_note)

    sleep_blocks = [
        (time(21, 30), 135, "1차 수면 — 야간 수유 전에 확보하는 가장 중요한 블록"),
        (time(0, 30), 135, "2차 수면"),
        (time(3, 30), 135, "3차 수면"),
    ]
    for at, minutes, note in sleep_blocks:
        daily(
            events,
            "아빠 수면",
            at,
            minutes,
            home,
            home_time,
            until,
            note + "\n아기가 잘 때 같이 잔다. 이 시간에 집안일을 하지 않는다.",
            alarms=[],
            busy=False,
        )

    # --- 주간 -------------------------------------------------------------
    def next_weekday(start: date, weekday: int) -> date:
        return start + timedelta(days=(weekday - start.weekday()) % 7)

    sunday = next_weekday(home, 6)
    weekly_until = f"FREQ=WEEKLY;UNTIL={until.strftime('%Y%m%d')}T235959Z"
    events.append(
        Event(
            "주간 재고 점검 · 장보기",
            datetime.combine(sunday, time(20, 0)),
            30,
            "분유, 기저귀(사이즈 확인), 물티슈, 아기 세제, 아빠 먹을 것.\n"
            "새벽에 떨어지면 방법이 없다. 일주일 치보다 조금 더 둔다.",
            weekly_until,
        )
    )
    events.append(
        Event(
            "주간 체중 · 컨디션 기록",
            datetime.combine(sunday, time(10, 0)),
            15,
            "몸무게, 하루 평균 수유량, 소변 기저귀 횟수를 적어 둔다. 검진 때 그대로 쓴다.",
            weekly_until,
        )
    )
    events.append(
        Event(
            "지원군에게 연락하기",
            datetime.combine(next_weekday(home, 2), time(11, 0)),
            15,
            "양가 부모님, 친구, 산후도우미 중 한 명에게 다음 주 일정을 미리 부탁한다.\n"
            "혼자 버티는 것보다 미리 부르는 쪽이 낫다.",
            weekly_until,
        )
    )

    # --- 행정 · 의료 (출생일 기준 일회성) ----------------------------------
    admin: list[tuple[int, str, time, str]] = [
        (
            7,
            "출생신고 준비",
            time(10, 0),
            "출생증명서, 신분증, 통장 사본 준비. 정부24 온라인 또는 주민센터.\n"
            "이름·한자·본을 미리 정해 둔다.",
        ),
        (
            14,
            "출생신고 하기 (기한 30일)",
            time(10, 0),
            "출생 후 30일 이내에 하지 않으면 과태료가 붙는다.\n"
            "'첫만남이용권·아동수당·부모급여'를 같은 자리에서 함께 신청할 수 있다.",
        ),
        (
            16,
            "영유아 건강검진 1차 예약 (생후 14~35일)",
            time(10, 0),
            "국가 무료 검진. 병원에 미리 전화해서 날짜를 잡는다.",
        ),
        (
            21,
            "BCG 접종 확인 (생후 4주 이내)",
            time(10, 0),
            "조리원이나 산부인과에서 이미 맞았는지 먼저 확인한다. 안 맞았으면 보건소 예약.",
        ),
        (
            25,
            "출생신고 마감 임박 — 아직이면 오늘 처리",
            time(9, 0),
            "기한이 닷새 남았다. 오늘 못 하면 주말·공휴일 때문에 넘어갈 수 있다.",
        ),
        (
            30,
            "B형간염 2차 접종 (생후 1개월)",
            time(10, 0),
            "1차는 출생 직후 병원에서 맞았을 것이다. 아기수첩의 접종 기록을 가져간다.",
        ),
        (
            45,
            "아동수당 · 부모급여 신청 확인",
            time(10, 0),
            "출생 후 60일 이내에 신청해야 태어난 달부터 소급해서 받는다. 늦으면 신청한 달부터다.",
        ),
    ]
    for offset, summary, at, note in admin:
        once(events, summary, birth + timedelta(days=offset), at, 30, note, alarms=[-60, 0])

    once(
        events,
        "조리원 퇴소 준비 — 집 세팅 점검",
        home - timedelta(days=1),
        time(19, 0),
        45,
        "젖병 소독 완료, 분유·기저귀 재고, 아기 침대와 온습도(22~24도 / 50~60%),\n"
        "소아과·응급실 번호 저장, 세탁 완료. 내일부터는 장 볼 시간이 없다.",
        alarms=[-30, 0],
    )
    return events


def render(events: list[Event]) -> str:
    created = datetime.utcnow()
    lines = [
        "BEGIN:VCALENDAR",
        f"PRODID:{PRODID}",
        "VERSION:2.0",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "X-WR-CALNAME:육아 일정",
        f"X-WR-TIMEZONE:{TZID}",
        "BEGIN:VTIMEZONE",
        f"TZID:{TZID}",
        "BEGIN:STANDARD",
        "DTSTART:19700101T000000",
        "TZOFFSETFROM:+0900",
        "TZOFFSETTO:+0900",
        "TZNAME:KST",
        "END:STANDARD",
        "END:VTIMEZONE",
    ]
    for event in sorted(events, key=lambda e: e.start):
        lines += event.to_ics(created)
    lines.append("END:VCALENDAR")
    return "\r\n".join(fold(line) for line in lines) + "\r\n"


def main() -> None:
    parser = argparse.ArgumentParser(
        description="신생아 돌봄 일정 .ics 생성기",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--birth", default="2026-09-21", help="출생일 YYYY-MM-DD")
    parser.add_argument("--home", default=None, help="집에 데려오는 날 (기본: 출생일 + --center-days)")
    parser.add_argument(
        "--center-days",
        type=int,
        default=18,
        help="출생일부터 집에 오기까지의 일수 (병원 + 조리원)",
    )
    parser.add_argument("--home-time", default="14:00", help="집 도착 예상 시각")
    parser.add_argument("--first-feed", default="06:00", help="하루 첫 수유 시각")
    parser.add_argument("--interval", type=int, default=3, help="수유 간격(시간)")
    parser.add_argument("--feed-minutes", type=int, default=40, help="수유 1회 소요 시간(분)")
    parser.add_argument("--weeks", type=int, default=8, help="반복 일정을 만들 주 수")
    parser.add_argument("--out", default="baby-care.ics", help="저장할 파일 경로")
    args = parser.parse_args()

    events = build(args)
    with open(args.out, "w", encoding="utf-8", newline="") as handle:
        handle.write(render(events))

    birth = datetime.strptime(args.birth, "%Y-%m-%d").date()
    home = (
        datetime.strptime(args.home, "%Y-%m-%d").date()
        if args.home
        else birth + timedelta(days=args.center_days)
    )
    print(f"{args.out} 생성 완료")
    print(f"  출생일 {birth} / 집 도착 {home} / 반복 {args.weeks}주")
    print(f"  일정 {len(events)}개 (수유 하루 {len(feed_times(datetime.strptime(args.first_feed, '%H:%M').time(), args.interval))}회)")


if __name__ == "__main__":
    main()
