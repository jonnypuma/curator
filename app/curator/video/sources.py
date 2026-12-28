"""Release source and edition names.

The source strings are the ones Kodi, Jellyfin and scene tools already match in
filenames and in a movie or episode `<source>` tag. Kodi reads `<edition>` as its
own field and leaves `<source>` in the .nfo for the library.
"""
from __future__ import annotations

import os
import re

# (label stored and written to <source>, video_source used for the format icon)
SOURCE_PRESETS = (
    ("UHD Remux", "UHD Bluray"),
    ("UHD Blu-ray", "UHD Bluray"),
    ("Complete UHD Blu-ray", "UHD Bluray"),
    ("UHD Rip", "UHD Bluray"),
    ("Blu-ray Remux", "Bluray"),
    ("Blu-ray", "Bluray"),
    ("Blu-ray Rip", "BD-Rip"),
    ("Complete Blu-ray", "Bluray"),
    ("HD-DVD Remux", "HD-DVD"),
    ("HD-DVD", "HD-DVD"),
    ("WEB-DL", "WEB-DL"),
    ("WEBRip", "WEB-Rip"),
    ("WEBCap", "WEB-Rip"),
    ("HDTV", "HDTV"),
    ("PDTV", "HDTV"),
    ("DSR", "HDTV"),
    ("TVRip", "HDTV"),
    ("DVD", "DVD"),
    ("DVDRip", "DVD"),
    ("HDRip", "DVD"),
    ("VHS", "VHS"),
    ("VHSRip", "VHS"),
    ("Screener", "Screener"),
    ("Telecine", "Telecine"),
    ("Telesync", "Telesync"),
    ("CAM", "CAM"),
    ("Workprint", "Workprint"),
    ("R5", "R5"),
)
SOURCE_LABELS = {label for label, _group in SOURCE_PRESETS}
_SOURCE_GROUP = {label.lower(): (label, group) for label, group in SOURCE_PRESETS}

EDITION_PRESETS = (
    "Director's Cut",
    "Extended Cut",
    "Theatrical Cut",
    "Unrated",
    "Uncut",
    "Remastered",
    "Restored",
    "IMAX",
    "IMAX Enhanced",
    "Final Cut",
    "Ultimate Cut",
    "Ultimate Collector's Edition",
    "Criterion",
    "Criterion Collection",
    "Open Matte",
    "Assembly Cut",
    "Bootleg Cut",
    "International Cut",
    "Hong Kong Cut",
    "Mandarin Cut",
    "Recut",
    "Vinegar Syndrome",
    "Special Edition",
    "Anniversary Edition",
    "Collector's Edition",
    "Limited Edition",
)

_EDITIONS = (
    (r"\bimax[-\s.]?enhanced\b", "IMAX Enhanced"),
    (r"\bdirector(?:['’]?s|[\s._]s)?[-\s.]?cut\b", "Director's Cut"),      # also "Director s Cut", an apostrophe lost
    (r"\bextended[-\s.]?cut\b", "Extended Cut"),
    (r"\bextended\b", "Extended Cut"),
    (r"\btheatrical([-\s.]?cut)?\b", "Theatrical Cut"),
    (r"\bunrated\b", "Unrated"),
    (r"\buncut\b", "Uncut"),
    (r"\bremastered\b", "Remastered"),
    (r"\brestored\b", "Restored"),
    (r"\bimax\b", "IMAX"),
    (r"\bfinal[-\s.]?cut\b", "Final Cut"),
    (r"\bultimate[-\s.]?collectors?[-\s.]?edition\b", "Ultimate Collector's Edition"),
    (r"\bultimate([-\s.]?(cut|edition))?\b", "Ultimate Cut"),
    (r"\bcriterion[-\s.]?collection\b", "Criterion Collection"),
    (r"\bcriterion\b", "Criterion"),
    (r"\bopen[-\s.]?matte\b", "Open Matte"),
    (r"\bassembly[-\s.]?cut\b", "Assembly Cut"),
    (r"\bbootleg[-\s.]?cut\b", "Bootleg Cut"),
    (r"\binternational[-\s.]?cut\b", "International Cut"),
    (r"\bhong[-\s.]?kong[-\s.]?cut\b", "Hong Kong Cut"),
    (r"\bmandarin[-\s.]?cut\b", "Mandarin Cut"),
    (r"\bre[-.\s]?cut\b", "Recut"),
    (r"\bvinegar[-\s.]?syndrome\b", "Vinegar Syndrome"),
    (r"\bspecial[-\s.]?edition\b", "Special Edition"),
    (r"\banniversary([-\s.]?edition)?\b", "Anniversary Edition"),
    (r"\bcollectors?[-\s.]?edition\b", "Collector's Edition"),
    (r"\blimited[-\s.]?edition\b", "Limited Edition"),       # LIMITED alone is a limited cinema release
    (r"\bdc\b", "Director's Cut"),
)

# NFO and filename spellings that mean one of the labels above.
_EDITION_ALIASES = {
    "directors cut": "Director's Cut",
    "director cut": "Director's Cut",
    "director s cut": "Director's Cut",
    "dc": "Director's Cut",
    "extended": "Extended Cut",
    "extended cut": "Extended Cut",
    "extended edition": "Extended Cut",
    "extended version": "Extended Cut",
    "theatrical": "Theatrical Cut",
    "theatrical cut": "Theatrical Cut",
    "theatrical edition": "Theatrical Cut",
    "theatrical version": "Theatrical Cut",
    "unrated": "Unrated",
    "unrated version": "Unrated",
    "unrated edition": "Unrated",
    "uncut": "Uncut",
    "uncut version": "Uncut",
    "uncut edition": "Uncut",
    "remastered": "Remastered",
    "remastered version": "Remastered",
    "remastered edition": "Remastered",
    "restored": "Restored",
    "restored version": "Restored",
    "imax enhanced": "IMAX Enhanced",
    "imax": "IMAX",
    "final cut": "Final Cut",
    "ultimate": "Ultimate Cut",
    "ultimate cut": "Ultimate Cut",
    "ultimate edition": "Ultimate Cut",
    "ultimate collectors edition": "Ultimate Collector's Edition",
    "ultimate collector edition": "Ultimate Collector's Edition",
    "criterion": "Criterion",
    "criterion collection": "Criterion Collection",
    "open matte": "Open Matte",
    "openmatte": "Open Matte",
    "assembly cut": "Assembly Cut",
    "bootleg cut": "Bootleg Cut",
    "international cut": "International Cut",
    "hong kong cut": "Hong Kong Cut",
    "mandarin cut": "Mandarin Cut",
    "recut": "Recut",
    "re cut": "Recut",
    "vinegar syndrome": "Vinegar Syndrome",
    "special edition": "Special Edition",
    "anniversary": "Anniversary Edition",
    "anniversary edition": "Anniversary Edition",
    "collectors edition": "Collector's Edition",
    "collector edition": "Collector's Edition",
    "limited": "Limited Edition",
    "limited edition": "Limited Edition",
    "standard edition": "Standard Edition",
    "4k": "4K",
}


# "50th Anniversary Edition", "25th.Anniversary", "40th_anniversary_edition": the number is part of the edition's name.
_NUMBERED_ANNIVERSARY = re.compile(r"(?<![a-z0-9])(\d{1,3})(?:st|nd|rd|th)[-\s._]*anniversary(?:[-\s._]*edition)?(?![a-z])")
PLAIN_ANNIVERSARY = "Anniversary Edition"


def _ordinal(number):
    number = int(number)
    if 10 <= number % 100 <= 13:
        return f"{number}th"
    return f"{number}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(number % 10, 'th') }"


def numbered_anniversary(text):
    """'50th Anniversary Edition' when the text names a numbered anniversary, else None."""
    match = _NUMBERED_ANNIVERSARY.search(str(text or "").lower())
    if not match or not int(match.group(1)):
        return None
    return f"{_ordinal(match.group(1))} {PLAIN_ANNIVERSARY}"


def _stem(name):
    from curator.video.naming import SUBTITLE_EXTS, VIDEO_EXTS

    base = os.path.basename(str(name or ""))
    root, ext = os.path.splitext(base)
    if ext.lower() in VIDEO_EXTS or ext.lower() in SUBTITLE_EXTS:
        base = root
    return base.lower()


def _has(pattern, text):
    return re.search(pattern, text) is not None


def canonical_source(label):
    """Return (source label, icon group). An empty label clears both."""
    text = str(label or "").strip()
    if not text:
        return None, None
    found = _SOURCE_GROUP.get(text.lower())
    if found:
        return found
    return text[:40], None


def _source_key(value):
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


_GROUP_KEY = {_source_key(label): _source_key(group) for label, group in SOURCE_PRESETS}


def source_covered(group, label):
    """True when the release format already says the source group: DVDRip is DVD, Blu-ray Remux is Blu-ray, UHD Remux
    is UHD Blu-ray, WEB-DL is WEB. Then the group is not shown a second time. The page uses the same rule."""
    group_key = _source_key(group)
    if not group_key:
        return True
    label_key = _source_key(label)
    return bool(label_key) and (group_key in label_key or _GROUP_KEY.get(label_key) == group_key)


def video_source_for(label):
    _label, group = canonical_source(label)
    return group


def _edition_key(label):
    text = str(label or "").lower().replace("'", "").replace("’", "")
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", text)).strip()


def canonical_edition(label):
    """One display name for an edition from a filename or an .nfo value.

    CRITERION_COLLECTION and Criterion.Collection both become Criterion Collection.
    A name that is not one of the known editions is title-cased.
    """
    text = str(label or "").strip()
    if not text:
        return None
    key = _edition_key(text)
    if key == "none":
        return None
    found = _EDITION_ALIASES.get(key)
    if found:
        return found
    numbered = numbered_anniversary(key)
    if numbered and _NUMBERED_ANNIVERSARY.fullmatch(key):
        return numbered                 # "50th anniversary" and "50TH_ANNIVERSARY_EDITION" are one name
    # A name of its own keeps its characters, such as the & in Black & White Edition. Dots and underscores from a
    # filename are word breaks.
    words = []
    for word in re.split(r"[\s._]+", text):
        lower = word.lower()
        if not word:
            continue
        if lower in ("imax", "uhd", "4k"):
            words.append(lower.upper())
        else:
            words.append(word[:1].upper() + word[1:].lower())
    return " ".join(words) or None


def classify_edition(name):
    """Edition named anywhere in a file or folder name.

    Criterion in the middle or at the end, as in Movie.1957.1080p.BluRay.Criterion, is the
    Criterion edition. Criterion Collection stays that longer name.
    """
    text = _stem(name)
    for pattern, label in _EDITIONS:
        match = re.search(pattern, text)
        if not match or (match.start() == 0 and _starts_the_title(text, match.end(), label)):
            continue
        if label == PLAIN_ANNIVERSARY:
            return numbered_anniversary(text) or label
        return label
    return None


_RELEASE_YEAR = re.compile(r"(?:^|[ ._(\[-])(?:19|20)\d{2}(?:$|[ ._)\]-])")
# Names of a label or a format, which are also put in front of a title: Criterion.Collection.Rashomon.1950.
_LEADING_EDITIONS = {"IMAX", "IMAX Enhanced", "Criterion", "Criterion Collection", "Vinegar Syndrome"}


def _starts_the_title(text, end, label):
    """True when the edition word opens a release name and more of the title follows before the year, as in
    Uncut.Gems.2019. An edition is written after the title."""
    if label in _LEADING_EDITIONS:
        return False
    year = _RELEASE_YEAR.search(text, end)
    return bool(year and re.search(r"[a-z0-9]", text[end:year.start()]))


def title_edition(name):
    """The edition an earlier version read from the first word of the title (Uncut Gems), or None."""
    text = _stem(name)
    for pattern, label in _EDITIONS:
        match = re.match(pattern, text)
        if match and _starts_the_title(text, match.end(), label):
            return label
    return None


def bare_limited(name):
    """True when a name says LIMITED without Edition: a limited cinema release, or a word of the title."""
    return re.search(r"\blimited\b(?![-\s._]*edition)", _stem(name)) is not None


_RESOLUTION = re.compile(r"\b(?:480|576|720|1080|1440|2160|4320)[pi]\b|\b(?:4k|uhd)\b", re.IGNORECASE)


def names_its_release(name):
    """True when a name is a release name (a year, and a resolution or a source)."""
    stem = _stem(os.path.basename(str(name or "")))
    if not _RELEASE_YEAR.search(stem):
        return False
    return bool(_RESOLUTION.search(stem) or classify_source(stem))


def edition_from_path(path):
    """Edition from the file name, then the folder name when the file does not say and is not a release name."""
    name = os.path.basename(str(path or ""))
    edition = classify_edition(name)
    if edition:
        return edition
    folder = os.path.basename(os.path.dirname(str(path or "")))
    if not folder or folder in {".", ".."} or older_release_folder(name, folder):
        return None
    return classify_edition(folder)


def older_release_folder(file_name, folder_name):
    """True when the folder is named after a release and the file after its own. Radarr and Sonarr keep the folder
    of the first release when a new file replaces it, so a Directors.Cut...1080p folder can hold a standard 2160p
    file; its edition says nothing about that file. A library folder such as "Title (Year) 50th Anniversary Edition"
    still names the edition of the file inside."""
    return names_its_release(file_name) and names_its_release(folder_name)


def release_hybrid(name):
    stem = _stem(name).strip()
    match = re.search(r"\bhybrid\b", stem, re.IGNORECASE)
    if not match:
        return False
    return match.start() > 0


_STEREO = (
    (r"\b(?:half[-.\s]?sbs|hsbs)\b", "HSBS"),
    (r"\b(?:full[-.\s]?sbs|fsbs)\b", "SBS"),
    (r"\b(?:half[-.\s]?(?:ou|over[-.\s]?under)|hou)\b", "HOU"),
    (r"\b(?:full[-.\s]?ou|over[-.\s]?under)\b", "OU"),
    (r"\bmvc\b", "MVC"),
    (r"\b3d\b", "3D"),
)


def classify_stereo(name):
    """3D layout from the filename: HSBS, SBS, HOU, OU, MVC, or plain 3D."""
    text = _stem(name)
    for pattern, label in _STEREO:
        if _has(pattern, text):
            return label
    if os.path.splitext(str(name or ""))[1].lower() == ".mk3d":
        return "MVC"
    return None


def classify_source(name, resolution=None, disc=False):
    """The release source printed in the filename, or None when it does not say.

    An .iso is a full disc. UHD Blu-ray on that disc is a complete UHD Blu-ray,
    including a 2160 token with no trailing p.
    """
    base = os.path.basename(str(name or ""))
    extension = os.path.splitext(base)[1].lower()
    text = _stem(name)
    uhd = resolution in ("4K", "8K") or _has(r"\b(2160p?|4320p?|uhd|4k|8k)\b", text)
    remux = _has(r"\b(remux|bd[-.\s]?remux|br[-.\s]?remux)\b", text)
    rip = _has(r"\b(bdrip|brrip|blu[-\s.]?ray[-\s.]?rip)\b", text)
    disk = _has(r"\b(br[-\s.]?disk|complete[-\s.]?bluray|complete[-\s.]?blu[-\s.]?ray|bdmv)\b", text)
    bluray = _has(r"\b(blu[-\s.]?ray|bluray|bd[-.\s]?remux|br[-.\s]?remux|bdmv)\b", text)
    full_disc = disc or extension == ".iso" or disk
    if _has(r"\b(hd[-\s.]?dvd|hddvd)\b", text):
        return "HD-DVD Remux" if remux else "HD-DVD"
    if _has(r"\b(web[-\s.]?dl|webdl)\b", text):
        return "WEB-DL"
    if _has(r"\bweb[-\s.]?cap\b", text):
        return "WEBCap"
    if _has(r"\bweb[-\s.]?rip\b", text):
        return "WEBRip"
    if _has(r"\bweb\b", text):
        return "WEB-DL"
    if _has(r"\b(dvdscr|screener|bdscr)\b", text):
        return "Screener"
    if _has(r"\b(telecine|hd[-\s.]?tc)\b", text) or _has(r"(?<=[.\s_-])tc(?:[.\s_-]|$)", text):
        return "Telecine"
    if _has(r"\b(telesync|hd[-\s.]?ts)\b", text) or _has(r"(?<=[.\s_-])ts(?:[.\s_-]|$)", text):
        return "Telesync"
    if _has(r"\b(hdcam|camrip)\b", text) or _has(r"(?<=[.\s_-])cam(?:[.\s_-]|$)", text):
        return "CAM"
    if _has(r"\bworkprint\b", text) or _has(r"(?<=[.\s_-])wp(?:[.\s_-]|$)", text):
        return "Workprint"
    if _has(r"(?<=[.\s_-])r5(?:[.\s_-]|$)", text):
        return "R5"
    if _has(r"\bpdtv\b", text):
        return "PDTV"
    if _has(r"\b(dsr|dsrip|satrip|dvbrip|dvb)\b", text):
        return "DSR"
    if _has(r"\btvrip\b", text):
        return "TVRip"
    if _has(r"\bhdtv\b", text):
        return "HDTV"
    if _has(r"\bdvd[.\s_-]*rip\b", text):
        return "DVDRip"
    if _has(r"\bhdrip\b", text):
        return "HDRip"
    if _has(r"\bvhsrip\b", text):
        return "VHSRip"
    if _has(r"\bvhs\b", text):
        return "VHS"
    if _has(r"\bdvd\b", text) and not uhd and not bluray:
        return "DVD"
    if full_disc and uhd:
        return "Complete UHD Blu-ray"
    if full_disc and bluray:
        return "Complete Blu-ray"
    if uhd and remux:
        return "UHD Remux"
    if uhd and rip:
        return "UHD Rip"
    if uhd and (bluray or disk):
        return "UHD Blu-ray"
    if disk:
        return "Complete Blu-ray"
    if remux and (bluray or not uhd):
        return "Blu-ray Remux"
    if rip:
        return "Blu-ray Rip"
    if bluray:
        return "Blu-ray"
    return None


def classify_path(path, resolution=None):
    """Source from the file name, then from the folder name when the file does not say."""
    disc = os.path.splitext(str(path or ""))[1].lower() == ".iso"
    source = classify_source(os.path.basename(str(path or "")), resolution, disc=disc)
    if source:
        return source
    folder = os.path.basename(os.path.dirname(str(path or "")))
    if not folder or folder in {".", ".."}:
        return None
    return classify_source(folder, resolution, disc=disc)
