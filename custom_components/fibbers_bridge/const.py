"""Constants for the Fibbers Bridge integration."""

from __future__ import annotations

DOMAIN = "fibbers_bridge"
PLATFORMS = ["sensor"]

# The Home Assistant core Apple TV integration whose connected pyatv object we
# borrow. We never depend on it being installed — every lookup degrades gracefully.
APPLE_TV_DOMAIN = "apple_tv"

# --- Philips Ambilight source --------------------------------------------------
#
# A config entry that carries CONF_HOST is a "Philips Ambilight TV" source: we
# talk to the TV's local JointSpace API (via ha-philipsjs) and read the colours
# the TV itself derives from whatever is on screen — including a games console or
# any other HDMI input, which artwork/metadata can never cover. Home Assistant's
# own philips_js integration deliberately refuses to expose these live colours
# ("would overload the event bus"), which is exactly the gap this bridge fills.

# Entry data keys (names kept identical to core philips_js so credentials paired
# there could be reused verbatim in the future).
CONF_API_VERSION = "api_version"
CONF_SECURED_TRANSPORT = "secured_transport"
CONF_SYSTEM = "system"

# Pairing identity presented to the TV (shown in its "paired apps" list).
PAIR_APP_ID = "fibbers.bridge"
PAIR_APP_NAME = "Fibbers Bridge"

# We prefer JointSpace v6 (v5+ TVs, incl. Titan OS); fall back to v1 for old sets.
API_VERSIONS = (6, 1)

# Ambilight read source: "processed" is the TV's post-processed colour (what the
# LEDs actually show); "measured" is the raw screen sample.
MODE_PROCESSED = "processed"
MODE_MEASURED = "measured"
AMBILIGHT_MODES = (MODE_PROCESSED, MODE_MEASURED)
DEFAULT_MODE = MODE_PROCESSED

# Relay tuning. Tuya (and most cheap Wi-Fi bulbs) drop packets when flooded, so
# we cap the poll/relay rate and skip near-identical colours (dead-band).
DEFAULT_RATE_HZ = 6
MIN_RATE_HZ = 1
MAX_RATE_HZ = 20
DEFAULT_DEADBAND = 8  # per-channel 0–255 delta below which we don't re-send

# Colour modes that can accept an rgb_color (HA converts as needed).
RGB_COLOR_MODES = frozenset({"hs", "rgb", "rgbw", "rgbww", "xy"})

# Dispatcher signal fired when a source reads a fresh colour (drives the sensor).
SIGNAL_SOURCE_UPDATE = f"{DOMAIN}_source_update"

# --- Remote key sequences ------------------------------------------------------
#
# Titan OS gives no feedback, so sequences run server-side with fixed timing
# (measured on a 43PUS7608/12) rather than one key per conversational round trip.

PHILIPS_JS_DOMAIN = "philips_js"

KEY_HOME = "Home"
KEY_BACK = "Back"
KEY_CONFIRM = "Confirm"

DEFAULT_KEY_DELAY_MS = 600  # pause after a cursor move
MAX_KEY_REPEAT = 100
MAX_KEY_STEPS = 500
MAX_WAIT_MS = 10000
MAX_SWEEP_NODES = 2000
DEFAULT_SETTLE_MS = 1200  # pause after Confirm (screen changes)
HOME_SETTLE_MS = 3000  # pause after Home / the anchor reset

# Screen-changing keys wait longer than a plain cursor move.
PER_KEY_SETTLE_MS = {KEY_HOME: HOME_SETTLE_MS, KEY_CONFIRM: DEFAULT_SETTLE_MS}

DIRECTIONS = {
    "up": "CursorUp",
    "down": "CursorDown",
    "left": "CursorLeft",
    "right": "CursorRight",
}
_OPPOSITE = {
    "CursorUp": "CursorDown",
    "CursorDown": "CursorUp",
    "CursorLeft": "CursorRight",
    "CursorRight": "CursorLeft",
}

# --- Probe journal -------------------------------------------------------------

PROBE_STORAGE_KEY = f"{DOMAIN}.probes"
PROBE_STORAGE_VERSION = 1
PROBE_OUTCOMES = ("works", "nothing", "error", "unknown")

# --- Apple TV Companion HID keys (atv_key) ---
# key -> pyatv FeatureName; the first group also takes an InputAction.
ATV_ACTION_KEYS = {
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "select": "Select",
    "menu": "Menu",
    "home": "Home",
}
ATV_KEYS = {
    **ATV_ACTION_KEYS,
    "play_pause": "PlayPause",
    "volume_up": "VolumeUp",
    "volume_down": "VolumeDown",
    "channel_up": "ChannelUp",
    "channel_down": "ChannelDown",
    "screensaver": "Screensaver",
    "guide": "Guide",
    "control_center": "ControlCenter",
}
# --- Enable Banking (bank balances + transactions for the finance cards) --------
#
# A config entry whose data has CONF_KIND == KIND_BANK reads one bank's accounts
# through Enable Banking (PSD2) and publishes the sensors the Fibbers finance
# cards read. See docs/BANKING.md.

CONF_KIND = "kind"
KIND_BANK = "enable_banking"
KIND_HOUSEHOLD = "household"  # the one entry for what the bank entries share
HOUSEHOLD_UNIQUE_ID = "household"

CONF_APPLICATION_ID = "application_id"
CONF_PRIVATE_KEY = "private_key"  # the PEM text; stays in the config entry
CONF_KEY_FILE = "key_file"  # the upload field in the config flow
CONF_COUNTRY = "country"
CONF_ASPSP = "aspsp"
CONF_PSU_TYPE = "psu_type"
CONF_REDIRECT_URL = "redirect_url"
CONF_SESSION_ID = "session_id"
CONF_VALID_UNTIL = "valid_until"
CONF_ACCOUNTS = "accounts"

# Options
OPT_SAVINGS_ACCOUNT = "savings_account"
OPT_PAYDAY_ENTITY = "payday_entity"
OPT_PAYDAY_DAY = "payday_day"
OPT_UPDATE_HOURS = "update_hours"
OPT_RULES = "rules"
OPT_EXTRA_OWN_IBANS = "extra_own_ibans"
OPT_PAYDAY_SHIFT = "payday_shift"
OPT_HOLIDAY_COUNTRY = "holiday_country"
OPT_DECEMBER_DAY = "december_day"
OPT_DECEMBER_WEEKDAY = "december_weekday"
OPT_STORE_BRANDS = "store_brands"
OPT_SAVINGS_PATTERN = "savings_pattern"
# The partner this entry is, and the role of each account (options step "person")
OPT_PERSON_NAME = "person_name"
OPT_ACCOUNT_ROLES = "account_roles"
OPT_INCOME_MATCH = "income_match"
OPT_INCOME_MIN_GAP_DAYS = "income_min_gap_days"
OPT_INCOME_AMOUNT = "income_amount"
OPT_ALLOWANCE_MATCH = "allowance_match"
OPT_ALLOWANCE_DAY = "allowance_day"
OPT_ALLOWANCE_PERSON = "allowance_person"
# The household entry's options. Until 0.14 these were on the oldest bank entry,
# which is where the migration reads them (HOUSEHOLD_OPTIONS).
OPT_GOAL_AMOUNT = "goal_amount"
OPT_GOAL_DATE = "goal_date"
OPT_MAIN_EARNER = "main_earner"
OPT_FIXED_COSTS = "fixed_costs"
OPT_SAVINGS_ANCHOR_AMOUNT = "savings_anchor_amount"
OPT_SAVINGS_ANCHOR_DATE = "savings_anchor_date"
OPT_TIGHT_THRESHOLD = "tight_threshold"
OPT_JOINT_NAME = "joint_account_name"
OPT_SAVINGS_NAME = "savings_account_name"

HOUSEHOLD_OPTIONS = (
    OPT_GOAL_AMOUNT,
    OPT_GOAL_DATE,
    OPT_MAIN_EARNER,
    OPT_FIXED_COSTS,
    OPT_SAVINGS_ANCHOR_AMOUNT,
    OPT_SAVINGS_ANCHOR_DATE,
    OPT_TIGHT_THRESHOLD,
    OPT_JOINT_NAME,
    OPT_SAVINGS_NAME,
    OPT_SAVINGS_ACCOUNT,
    OPT_HOLIDAY_COUNTRY,
)

NO_SAVINGS_ACCOUNT = "none"
DEFAULT_PAYDAY_ENTITY = "input_datetime.salarisdag"
DEFAULT_PAYDAY_DAY = 25
DEFAULT_PAYDAY_SHIFT = "previous"
DEFAULT_HOLIDAY_COUNTRY = "NL"  # when Home Assistant has no country set
DEFAULT_DECEMBER_DAY = 0  # 0: the same day as the other months
DEFAULT_DECEMBER_WEEKDAY = "none"
DEFAULT_ALLOWANCE_DAY = 20
DEFAULT_INCOME_AMOUNT = "last"
DEFAULT_JOINT_NAME = "Joint"
DEFAULT_SAVINGS_NAME = "Savings"
DEFAULT_TIGHT_THRESHOLD = 10  # a day budget below this is tight
# PSD2 lets a bank refuse more than 4 unattended reads a day per account. 8 h is 3,
# which leaves room for a manual bank_refresh; 6 h is the floor.
DEFAULT_UPDATE_HOURS = 8
MIN_UPDATE_HOURS = 6
MAX_UPDATE_HOURS = 24
MIN_REFRESH_GAP_S = 3600  # bank_refresh within this of the last read is refused

BANK_STORAGE_VERSION = 1
BANK_HISTORY_DAYS = 400  # what the first fetch asks for
BANK_MAX_PERIODS = 13  # salary periods (and months) bank_periods and bank_query reach back
BANK_DOCS_URL = "https://github.com/Elian0213/fibbers-bridge/blob/main/docs/BANKING.md"
MIGRATION_DOCS_URL = "https://github.com/Elian0213/fibbers-bridge/blob/main/docs/MIGRATION.md"
CONSENT_MARGIN_S = 300  # ask the bank for a little less than its maximum
DEFAULT_CONSENT_DAYS = 90  # when the bank doesn't say how long it allows
REAUTH_BEFORE_DAYS = 7  # start re-authorisation this long before access ends
MAX_KEY_FILE_BYTES = 32 * 1024
ISSUE_CONSENT_EXPIRING = "consent_expiring"
ISSUE_KEY_REJECTED = "key_rejected"
ISSUE_ENTITIES_REPLACED = "entities_replaced"

# Bank options of entry minor version 1: renamed, and dropped with the wallets and
# plans. async_migrate_entry maps them for minor version 2.
RENAMED_OPTIONS = {"own_ibans": OPT_EXTRA_OWN_IBANS, "salary_keywords": OPT_INCOME_MATCH}
REMOVED_OPTIONS = (
    "household_income",
    "fixed_categories",
    "savings_balance_entity",
    "plan_entity",
    "budget_pattern",
)
