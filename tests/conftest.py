import contextlib
import io
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent_brain import triggers as T  # noqa: E402
from agent_brain.cli import main  # noqa: E402
from agent_brain.core import Brain  # noqa: E402

# (key, summary, type, tags, entities, priority, created_days_ago, due_in_days)
FIXTURE = [
    ("maria_bday", "Maria (daughter) birthday is May 3; she likes lilies, not roses.", "person", ["birthday", "gifts"], ["person:maria"], 2, 200, None),
    ("maria_home", "Maria lives in Denver with her husband Carlos and works as a nurse.", "person", ["location"], ["person:maria"], 2, 300, None),
    ("bob_plants", "Robert (neighbor) goes by Bob; he waters the plants when we travel.", "person", ["neighbors", "travel"], ["person:robert"], 2, 120, None),
    ("liz_calls", "Elizabeth (sister) calls every Sunday evening around 7 PM.", "person", ["calls"], ["person:elizabeth"], 2, 90, None),
    ("liz_allergy", "Elizabeth is allergic to shellfish; never pick seafood places when she visits.", "rule", ["allergy", "food"], ["person:elizabeth"], 1, 400, None),
    ("patel", "Dr. Patel (cardiologist) appointment every 6 months; last visit 2026-10-20.", "person", ["doctor", "health"], ["person:dr-patel"], 2, 60, None),
    ("meds", "Takes 10 mg lisinopril every morning with breakfast.", "routine", ["medication", "health"], [], 1, 500, None),
    ("oil", "Blue pickup (F-150): oil change every 7,500 miles at the dealer on Main St; last at 48,200 mi.", "thing", ["car", "maintenance"], ["thing:blue-pickup"], 2, 45, None),
    ("registration", "Blue pickup registration renews every March; renew online at the DMV site.", "thing", ["car", "registration"], ["thing:blue-pickup"], 2, 210, None),
    ("tires", "Tire rotation for the blue pickup is due with the next oil change.", "thing", ["car", "tires"], ["thing:blue-pickup"], 3, 45, None),
    ("fridge", "Kenmore fridge water filter is replaced every 6 months; part number is on the inside door.", "thing", ["fridge", "appliances"], ["thing:kenmore-fridge"], 2, 150, None),
    ("furnace", "Furnace filter size is 16x25x1; change it every 90 days.", "thing", ["furnace", "hvac"], ["thing:furnace"], 2, 100, None),
    ("cabin_water", "Lake cabin is at Pine Lake, 2 hours north; water must be shut off before November.", "place", ["cabin", "winterize"], ["place:lake-cabin"], 2, 330, None),
    ("cabin_wifi", "Lake cabin wifi is spotty; the cell booster is in the hall closet.", "place", ["cabin", "internet"], ["place:lake-cabin"], 3, 330, None),
    ("leo_soccer", "Grandson Leo plays soccer on Saturday mornings at Westfield Park.", "person", ["soccer", "grandkids"], ["person:leo"], 2, 40, None),
    ("ava_piano", "Granddaughter Ava has piano lessons on Tuesdays at 4 PM.", "person", ["piano", "grandkids"], ["person:ava"], 2, 40, None),
    ("leo_bday", "Leo (grandson) birthday is June 9; he loves dinosaurs and Lego.", "person", ["birthday", "gifts"], ["person:leo"], 2, 220, None),
    ("ava_bday", "Ava (granddaughter) birthday is February 2; she wants art supplies.", "person", ["birthday", "gifts"], ["person:ava"], 2, 220, None),
    ("sat_appts", "Prefers Saturday-morning appointments; avoid Mondays.", "preference", ["scheduling"], [], 2, 70, None),
    ("plain", "Likes short, plain answers with no jargon.", "preference", ["communication"], [], 1, 400, None),
    ("church", "St. Mark's church service is Sundays at 9 AM; ushers on the first Sunday of the month.", "place", ["church", "volunteer"], ["place:st-marks"], 2, 365, None),
    ("tom", "Tom (brother) lives in Phoenix and trades fishing reports by text.", "person", ["fishing"], ["person:tom"], 2, 250, None),
    ("license", "Fishing license renews every April 1 online through the state wildlife site.", "event", ["fishing", "license"], [], 2, 250, None),
    ("boat", "Boat (14 ft aluminum) is stored in Tom's garage over the winter.", "thing", ["boat", "storage"], ["thing:boat"], 2, 260, None),
    ("sam", "Sam (mechanic) at Main Street Auto handles anything the dealer won't touch.", "person", ["car", "mechanic"], ["person:sam"], 2, 180, None),
    ("medicare", "Medicare Part D plan review happens every October during open enrollment.", "event", ["medicare", "insurance"], [], 2, 300, None),
    ("insurance", "Home insurance with State Farm renews in August; agent is Linda Gomez.", "thing", ["insurance"], ["person:linda-gomez"], 2, 280, None),
    ("lawn", "Lawn service mows every Thursday from April to October and costs $45 per visit.", "routine", ["lawn", "yard"], [], 2, 200, None),
    ("sprinklers", "Sprinkler lines must be blown out before the first freeze in late October.", "routine", ["sprinklers", "yard"], [], 2, 200, None),
    ("biscuit", "Biscuit (beagle) gets a heartworm pill on the 1st of each month.", "routine", ["dog", "pets"], ["pet:biscuit"], 1, 150, None),
    ("vet", "Biscuit's vet is Dr. Kim at Oak Animal Clinic.", "person", ["vet"], ["pet:biscuit"], 2, 150, None),
    ("rosas", "Favorite restaurant is Rosa's Cantina; always orders the chile relleno.", "preference", ["restaurants"], [], 2, 160, None),
    ("cilantro", "Dislikes cilantro in any dish.", "preference", ["food"], [], 2, 160, None),
    ("electric", "Electric bill is on autopay from the checking account ending 4421.", "thing", ["bills", "electric"], [], 2, 90, None),
    ("water_bill", "Water bill comes quarterly and is paid by mailed check.", "thing", ["bills", "water"], [], 2, 90, None),
    ("roof", "Decided to replace the roof in spring 2027 with Summit Roofing after three quotes.", "decision", ["roof"], ["project:roof"], 2, 35, None),
    ("paper", "Decided not to renew the newspaper subscription.", "decision", ["subscriptions"], [], 2, 50, None),
    ("garden", "Plant tomatoes after Mother's Day in the raised bed by the fence.", "project", ["garden"], ["project:garden"], 2, 210, None),
    ("phone_pref", "Prefers phone calls over email for anything urgent.", "preference", ["communication"], [], 2, 80, None),
    ("bookclub", "Book club meets the second Wednesday of each month at the library.", "routine", ["bookclub"], [], 2, 120, None),
    ("walk", "Walks 2 miles every morning before breakfast for blood pressure.", "routine", ["exercise", "health"], [], 2, 120, None),
    ("coffee", "Coffee: black, medium roast; buys beans at the farmers market.", "preference", ["coffee"], [], 2, 200, None),
    ("laptop", "Laptop is a 2021 Dell; backups go to the external drive every Friday.", "thing", ["computer", "backups"], ["thing:laptop"], 2, 140, None),
    ("phone", "Phone is an iPhone 13; screen protector was replaced in June.", "thing", ["phone"], ["thing:phone"], 3, 140, None),
    ("renew_reg", "Renew the pickup registration online before the March deadline", "commitment", ["registration"], ["thing:blue-pickup"], 2, 5, 2),
    ("call_patel", "Call Dr. Patel's office to schedule the six-month checkup", "commitment", ["doctor"], ["person:dr-patel"], 2, 10, -3),
    ("ava_card", "Send Ava a birthday card", "commitment", ["birthday"], ["person:ava"], 2, 3, 30),
]

SEED_ALIASES = {
    "thing:blue-pickup": ["truck", "my truck", "the f-150"],
    "place:lake-cabin": ["the lake place", "up north"],
    "person:dr-patel": ["heart doctor"],
}

# hand-written, realistic prompts: (question, [expected keys], split)
HAND_CASES = [
    ("When is Maria's birthday?", ["maria_bday"], "train"),
    ("What should I get my daughter for her birthday?", ["maria_bday"], "holdout"),
    ("Where does Maria live these days?", ["maria_home"], "train"),
    ("Can Bob water the plants while we're away?", ["bob_plants"], "holdout"),
    ("When does my sister usually call?", ["liz_calls"], "train"),
    ("Liz is visiting, any food issues to watch for?", ["liz_allergy"], "holdout"),
    ("When is my next heart doctor appointment?", ["patel"], "train"),
    ("What medication do I take in the morning?", ["meds"], "holdout"),
    ("Is the truck due for an oil change?", ["oil"], "train"),
    ("When does the pickup registration renew?", ["registration"], "holdout"),
    ("What size furnace filter do I need?", ["furnace"], "train"),
    ("When do I need to shut the water off up north?", ["cabin_water"], "holdout"),
    ("What day is Leo's soccer?", ["leo_soccer"], "train"),
    ("What time are Ava's piano lessons?", ["ava_piano"], "holdout"),
    ("Gift ideas for my grandson", ["leo_bday"], "train"),
    ("Which day should I book appointments on?", ["sat_appts"], "holdout"),
    ("What time is church on Sunday?", ["church"], "train"),
    ("Where's the boat kept for winter?", ["boat"], "holdout"),
    ("Who's the mechanic I like?", ["sam"], "train"),
    ("When is the Medicare plan review?", ["medicare"], "holdout"),
    ("Who is my home insurance agent?", ["insurance"], "train"),
    ("How much does the lawn service cost?", ["lawn"], "holdout"),
    ("When does Biscuit get his heartworm pill?", ["biscuit"], "train"),
    ("What did I decide about the roof?", ["roof"], "holdout"),
    ("When should I plant tomatoes?", ["garden"], "train"),
    ("Book club this month, which Wednesday?", ["bookclub"], "holdout"),
    ("How do I take my coffee?", ["coffee"], "train"),
    ("Check the furnace filter and when Ava's birthday is", ["furnace", "ava_bday"], "holdout"),
    ("When does my fishing license renew?", ["license"], "train"),
    ("Is the electric bill on autopay?", ["electric"], "holdout"),
    ("Who is Biscuit's vet?", ["vet"], "train"),
    ("Is the wifi any good at the lake place?", ["cabin_wifi"], "holdout"),
    ("What's the fridge filter schedule?", ["fridge"], "train"),
    ("Where do laptop backups go?", ["laptop"], "holdout"),
]
NEGATIVES = ["What's the weather tomorrow?", "Tell me a joke", "What is 17 times 23?", "Translate hello into French"]


@pytest.fixture(autouse=True)
def _hermetic(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_TEST", "1")
    monkeypatch.setenv("BRAIN_LIVE_DIR", str(tmp_path / "live-brain-never-written"))
    monkeypatch.setenv("BRAIN_DIR", str(tmp_path / "brain"))
    for k in list(os.environ):
        if k.startswith(("BRAIN_FAKE_", "BRAIN_AGENT", "BRAIN_NO_", "BRAIN_DELTA_", "BRAIN_FLEET_")):
            monkeypatch.delenv(k, raising=False)
    yield


class CLI:
    def __init__(self, root):
        self.root = Path(root)

    def __call__(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["--dir", str(self.root)] + [str(a) for a in args])
        return code, out.getvalue(), err.getvalue()


@pytest.fixture
def cli(tmp_path):
    c = CLI(tmp_path / "brain")
    code, out, err = c("init")
    assert code == 0, err
    return c


def load_fixture(root):
    b = Brain(root)
    ids = {}
    now = datetime.now().astimezone()
    for key, summary, typ, tags, ents, pr, ago, due in FIXTURE:
        created = (now - timedelta(days=ago)).isoformat(timespec="seconds")
        dd = (date.today() + timedelta(days=due)).isoformat() if due is not None else None
        row = b.remember(summary, type=typ, tags=tags, entities=ents, priority=pr, created=created, due=dd,
                         source="fixture")
        ids[key] = row["id"]
    tmap = T.load(b.triggers_path)
    for ent, als in SEED_ALIASES.items():
        tmap["entities"].setdefault(ent, {"aliases": [], "boost": 1.0})["aliases"].extend(als)
    T.save(b.triggers_path, tmap)
    b.close()
    return ids


@pytest.fixture
def loaded(cli):
    ids = load_fixture(cli.root)
    code, out, err = cli("train-triggers", "--apply")
    assert code == 0, err
    return cli, ids
