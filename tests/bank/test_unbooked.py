"""What is paid and not booked yet, from the balance: the fixed number, the day, and a made-up
bank that checks it never says more than there is."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, datetime, timedelta
import random
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from custom_components.fibbers_bridge.finance import unbooked
from custom_components.fibbers_bridge.finance.unbooked import Lot, Open

ZONE = ZoneInfo("Europe/Amsterdam")
START = 500.0  # on the account before the first payment


def at(moment: str) -> datetime:
    """`04 09:00`, in March unless it says another month."""
    return datetime.fromisoformat(f"2031-{'' if '-' in moment else '03-'}{moment}").replace(
        tzinfo=ZONE
    )


class Bank:
    """One account. A purchase leaves the balance at once and is listed when it's booked."""

    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {"old": {"d": "2031-01-02", "a": -10.0}}
        self.balance = START - 10
        self.state: unbooked.State | None = None
        self.now = at("01 09:00")

    def buy(self, amount: float) -> None:
        self.balance = round(self.balance - amount, 2)

    def book(
        self, amount: float, booked: str, made: str | None = None, key: str | None = None
    ) -> None:
        """List a payment; `made` is its day and time."""
        tx: dict[str, Any] = {"d": f"2031-03-{booked}", "a": -amount}
        if made:
            tx |= {"made": f"2031-03-{made[:2]}", "t": made[3:]}
        self.rows[key or f"{booked}-{amount}-{made}"] = tx

    def read(self, moment: str, **more: Any) -> Open | None:
        self.now = at(moment)
        self.state = unbooked.after_read(
            self.state,
            self.rows,
            more.pop("balance", self.balance),
            more.pop("kind", "XPCD"),
            self.now,
            **more,
        )
        return self.open()

    def open(self) -> Open | None:
        return unbooked.still_open(self.state, (), self.now.date())


@pytest.fixture
def bank() -> Bank:
    """Read four days up to the 3rd without anything unbooked, so the fixed number is known."""
    found = Bank()
    for day in ("02-28", "01", "02", "03"):
        for hour in ("09:00", "13:00", "20:00"):
            found.read(f"{day} {hour}")
    return found


def lots(found: Open | None) -> list[tuple[float, int | None]] | None:
    return None if found is None else [(lot.amount, lot.day and lot.day.day) for lot in found.lots]


def test_nothing_is_said_during_the_first_three_days() -> None:
    bank = Bank()
    assert [
        bank.read(f"{day:02d} {hour}") for day in (1, 2, 3) for hour in ("09:00", "13:00", "20:00")
    ] == [None] * 9
    assert lots(bank.read("04 09:00")) == []


@pytest.mark.parametrize(
    ("bought", "seen", "day"),
    [
        ("21:00", "04 09:00", 3),
        ("08:00", "04 09:00", 3),
        ("12:30", "04 13:00", 4),
        ("19:00", "04 20:00", 4),
        ("?", "04 14:00", None),
        ("?", "05 09:00", None),
    ],
    ids=[
        "the evening before",
        "early",
        "at noon",
        "in the evening",
        "a first read at 14:00",
        "a day missed",
    ],
)
def test_the_day_it_counts_on(bank: Bank, bought: str, seen: str, day: int | None) -> None:
    if day == 4:
        assert lots(bank.read("04 09:00")) == []
    bank.buy(37)
    assert lots(bank.read(seen)) == [(37, day)]


def test_a_read_by_hand_after_the_first_counts_today(bank: Bank) -> None:
    bank.read("04 09:00")
    bank.buy(37)
    assert lots(bank.read("04 10:30")) == [(37, 4)]


def test_booked_the_next_day_takes_it_off(bank: Bank) -> None:
    bank.read("04 09:00")
    bank.buy(37)
    bank.read("04 13:00")
    bank.buy(20)
    assert lots(bank.read("04 20:00")) == [(37, 4), (20, 4)]
    bank.buy(5)
    bank.book(37, "05", "04 12:30")
    bank.book(20, "05", "04 18:00")
    assert lots(bank.read("05 09:00")) == [(5, 4)]


def test_booked_in_two_parts(bank: Bank) -> None:
    bank.buy(80)
    assert lots(bank.read("04 09:00")) == [(80, 3)]
    bank.book(50, "04", "03 21:00")
    assert lots(bank.read("04 13:00")) == [(30, 3)]
    bank.book(30, "05", "03 21:00")
    assert lots(bank.read("05 09:00")) == []


def test_never_booked(bank: Bank) -> None:
    bank.buy(80)
    bank.read("04 09:00")
    bank.buy(12)
    assert lots(bank.read("04 13:00")) == [(80, 3), (12, 4)]
    bank.buy(-80)
    assert lots(bank.read("04 20:00")) == [(12, 4)]


def test_a_weekend(bank: Bank) -> None:
    """Friday 7 to Monday 10 March: nothing is booked, and the number stays what it was."""
    for day in (4, 5, 6):
        bank.read(f"{day:02d} 09:00")
    for day in (7, 8, 9):
        bank.read(f"{day:02d} 09:00")
        bank.buy(day)
        bank.read(f"{day:02d} 20:00")
    assert lots(bank.open()) == [(7, 7), (8, 8), (9, 9)]
    for day in (7, 8, 9):
        bank.book(day, "10", f"{day:02d} 15:00")
    assert lots(bank.read("10 09:00")) == []


@pytest.mark.parametrize("wrong", [{"balance": 0.0}, {"balance": None}, {"whole": False}])
def test_a_read_that_went_wrong_says_nothing(bank: Bank, wrong: dict[str, Any]) -> None:
    bank.buy(37)
    assert lots(bank.read("04 09:00")) == [(37, 3)]
    assert bank.read("04 13:00", **wrong) is None
    bank.buy(20)
    # What went since can't be put on a day; what was known is.
    assert lots(bank.read("04 20:00")) == [(37, 3), (20, None)]


def test_another_kind_of_balance_starts_over(bank: Bank) -> None:
    assert bank.read("04 09:00", kind="ITBD") is None


def test_money_in_that_is_not_listed(bank: Bank) -> None:
    bank.buy(-1700)
    found = bank.read("04 09:00")
    assert found == Open(above=1700)
    bank.rows["wages"] = {"d": "2031-03-04", "a": 1700.0}
    assert lots(bank.read("04 13:00")) == []


def test_money_in_between_the_balance_and_the_payments(bank: Bank) -> None:
    """The list has it, the balance was asked a moment earlier."""
    bank.rows["wages"] = {"d": "2031-03-04", "a": 1700.0}
    assert bank.read("04 09:00") is None
    bank.buy(-1700)
    assert lots(bank.read("04 13:00")) == []


def test_money_in_can_hide_behind_other_money_in(bank: Bank) -> None:
    """50 that isn't listed yet makes a purchase look smaller; what comes in after that must not
    pass for the rest of it."""
    bank.buy(-50)
    bank.buy(117.47)
    assert lots(bank.read("04 09:00")) == [(67.47, 3)]
    bank.rows["fifty"] = {"d": "2031-03-05", "a": 50.0}
    bank.book(117.47, "05", "03 21:00")
    bank.rows["more"] = {"d": "2031-03-05", "a": 57.98}  # not in the balance yet
    assert bank.read("05 09:00") is None


def test_one_that_is_never_booked_ends(bank: Bank) -> None:
    bank.buy(37)
    for day in range(4, 12):
        bank.read(f"{day:02d} 09:00")
    assert lots(bank.open()) == [(37, 3)]
    assert bank.read("12 09:00") is None


def test_older_history_moves_nothing(bank: Bank) -> None:
    bank.buy(37)
    bank.read("04 09:00")
    bank.rows["older"] = {"d": "2030-12-30", "a": -300.0}
    assert lots(bank.read("04 13:00")) == [(37, 3)]


def test_what_is_spent_every_day_is_learned_in_hindsight() -> None:
    """No read has everything booked: each evening something new is off the balance."""
    bank = Bank()
    for day in range(1, 8):
        for n, amount in ((1, 3 + day), (2, 5 + day)):
            if day > 1:
                bank.book(amount - 1, f"{day:02d}", f"{day - 1:02d} {10 + n * 4}:30")
        bank.read(f"{day:02d} 09:00")
        bank.buy(3 + day)
        # made at 14:30 and 18:30
        bank.buy(5 + day)
        found = bank.read(f"{day:02d} 20:00")
    assert lots(found) == [(8 + 2 * 7, 7)]


# --- a made-up bank ---------------------------------------------------------------------


def _month(rnd: random.Random) -> Iterator[tuple[datetime, Open | None, float]]:
    """A month of one account: (the read, what is said, what really isn't booked)."""
    rows: dict[str, dict[str, Any]] = {}
    balance = 1000.0
    waiting: list[tuple[datetime, float, datetime]] = []  # made, amount, listed from
    money_in: list[tuple[float, datetime]] = []
    state: unbooked.State | None = None
    events: list[tuple[datetime, str]] = []
    first = datetime(2031, 3, 1, tzinfo=ZONE)
    for day in range(31):
        midnight = first + timedelta(days=day)
        for hour, chance in ((9, 0.95), (13, 0.95), (20, 0.95)):
            if rnd.random() < chance:
                events.append((midnight + timedelta(hours=hour, minutes=rnd.randrange(10)), "read"))
        events += [
            (midnight + timedelta(minutes=rnd.randrange(7 * 60, 24 * 60)), "buy")
            for _ in range(rnd.randrange(4))
        ]
        if rnd.random() < 0.15:
            events.append((midnight + timedelta(minutes=rnd.randrange(24 * 60)), "income"))
        if rnd.random() < 0.15:
            events.append((midnight + timedelta(minutes=rnd.randrange(7 * 60)), "debit"))
    for moment, what in sorted(events):
        day = moment.date()
        if what == "buy":
            amount = round(rnd.uniform(1, 120), 2)
            balance = round(balance - amount, 2)
            booked = day + timedelta(days=1)
            while booked.weekday() >= 5:
                booked += timedelta(days=1)
            listed = datetime(
                booked.year, booked.month, booked.day, rnd.randrange(5, 12), tzinfo=ZONE
            )
            if rnd.random() < 0.05:  # cancelled: back on the balance, never listed
                listed = moment + timedelta(days=60)
            waiting.append((moment, amount, listed))
        elif what == "income":
            amount = rnd.choice((50.0, round(rnd.uniform(5, 2000), 2)))
            balance = round(balance + amount, 2)
            money_in.append((amount, moment + timedelta(hours=rnd.choice((0, 0, 0, 6)))))
        elif what == "debit":
            amount = round(rnd.uniform(5, 300), 2)
            balance = round(balance - amount, 2)
            rows[f"debit-{moment}"] = {"d": day.isoformat(), "a": -amount}
        else:
            for one in list(waiting):
                made, amount, listed = one
                if listed <= moment:
                    waiting.remove(one)
                    rows[f"card-{made}-{amount}"] = {
                        "d": day.isoformat(), "a": -amount, "made": made.date().isoformat(), "t": f"{made:%H:%M}"
                    }  # fmt: skip
                elif (listed - made).days > 30 and (moment - made).days >= 3:
                    waiting.remove(one)
                    balance = round(balance + amount, 2)
            for got in list(money_in):
                if got[1] <= moment:
                    money_in.remove(got)
                    rows[f"in-{got[1]}-{got[0]}"] = {"d": day.isoformat(), "a": got[0]}
            told = 0.0 if rnd.random() < 0.03 else balance
            if rnd.random() < 0.03:  # comes in after the balance was asked and before the payments
                amount = round(rnd.uniform(5, 2000), 2)
                rows[f"in-{moment}"] = {"d": day.isoformat(), "a": amount}
                balance = round(balance + amount, 2)
            state = unbooked.after_read(state, rows, told, "XPCD", moment)
            yield (
                moment,
                unbooked.still_open(state, (), day),
                round(sum(amount for _, amount, _ in waiting), 2),
            )


@pytest.mark.parametrize("seed", range(60))
def test_it_never_says_more_than_there_is(seed: int) -> None:
    said = right = 0
    for moment, found, really in _month(random.Random(seed)):
        if found is None or found.above:
            continue
        said += 1
        assert found.total <= really + 0.001, moment
        right += found.total == really
    assert said > 15 and right / said > 0.8


# --- the household ----------------------------------------------------------------------

DAY = date(2031, 3, 4)


def spent(accounts: dict[str, Open | None], transfers=(), expected=()) -> tuple[float, float]:
    found = unbooked.spending(accounts, transfers, [(None, amount) for amount in expected])
    return found.total, found.held


def one(*amounts: float, pending: tuple[float, ...] = ()) -> Open:
    return Open(tuple(Lot(amount, DAY) for amount in amounts), pending)


def test_two_accounts_add_up() -> None:
    assert spent({"a": one(37), "b": one(20), "c": None}) == (57, 0)


def test_an_own_transfer_halfway() -> None:
    # Listed where it came in, or only on that balance.
    assert spent({"a": one(287), "b": one()}, [("a", 250)]) == (37, 0)
    assert spent({"a": one(250), "b": Open(above=250)}) == (0, 0)
    # More than is open: it was booked here already.
    assert spent({"a": one(37)}, [("a", 250)]) == (37, 0)


def test_a_bill_that_is_expected_is_held() -> None:
    assert spent({"a": one(118.4)}, expected=[118.4, 96.2]) == (0, 118.4)
    assert spent({"a": one(118.4, 118.4)}, expected=[118.4]) == (118.4, 118.4)
    assert spent({"a": one(118.41)}, expected=[118.4]) == (118.41, 0)
    # Together with a purchase only when the bank lists it apart.
    assert spent({"a": one(155.4)}, expected=[118.4]) == (155.4, 0)
    assert spent({"a": one(155.4, pending=(118.4,))}, expected=[118.4]) == (37, 118.4)


def test_pending_payments_never_add_to_it() -> None:
    assert spent({"a": one(pending=(30.0,))}, expected=[30.0]) == (0, 0)


def test_unknown_everywhere() -> None:
    assert unbooked.spending({"a": None}, (), ()).known is False


def taken(
    accounts: dict[str, Open | None], *expected: tuple[str | None, float]
) -> tuple[tuple[str, float], ...]:
    return unbooked.spending(accounts, (), expected).taken


def test_what_is_held_comes_from_its_own_account_first() -> None:
    both = {"a": one(24), "b": one(24)}
    assert taken(both, ("b", 24)) == (("b", 24),)
    assert taken(both, ("a", 24)) == taken(both, (None, 24)) == (("a", 24),)
    # Only another has it: held as before, from there.
    assert taken({"a": one(24), "b": one(5)}, ("b", 24)) == (("a", 24),)
    assert taken(both, ("b", 24), ("b", 24)) == (("b", 24), ("a", 24))


def test_whose_it_is_never_changes_how_much_is_held() -> None:
    # In order: 24 out of the 50 of a, and then 50 is nowhere. Own first would find both.
    accounts = {"a": one(50, pending=(24,)), "b": one(24)}
    assert taken(accounts, ("b", 24), ("a", 50)) == (("a", 24),)
    dice = random.Random(1)
    for _ in range(3000):
        some = {
            key: one(
                *(dice.choice((10, 24, 34, 50)) for _ in range(dice.randrange(4))),
                pending=tuple(dice.choice((10, 24, 34)) for _ in range(dice.randrange(3))),
            )
            for key in "abc"
        }
        expected = [
            (dice.choice("abc"), dice.choice((10, 24, 34, 50))) for _ in range(dice.randrange(5))
        ]
        known, unknown = (
            unbooked.spending(some, (), e) for e in (expected, [(None, a) for _, a in expected])
        )
        assert (known.held, known.total) == (unknown.held, unknown.total)
