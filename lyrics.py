"""Local Mandarin lyric retrieval over saved speech segments."""
from collections import deque
from functools import lru_cache
import re

import index
import speech

INITIAL = re.compile(r"^(zh|ch|sh|[bpmfdtnlgkhjqxrzcsyw])")
CONFUSABLE = ({"z", "zh", "c", "ch", "s", "sh"}, {"g", "k", "h"}, {"n", "l"},
              {"j", "q", "x"}, {"d", "t"}, {"b", "p"})


@lru_cache(maxsize=4096)
def syllables(text):
    from pypinyin import lazy_pinyin
    return tuple(lazy_pinyin("".join(c for c in text if "\u3400" <= c <= "\u9fff")))


@lru_cache(maxsize=4096)
def difference(a, b):
    if a == b:
        return 0.
    ia, ib = INITIAL.match(a), INITIAL.match(b)
    x, y = ia[0] if ia else "", ib[0] if ib else ""
    u, v = a[len(x):], b[len(y):]
    close_initial = x == y or any(x in group and y in group for group in CONFUSABLE)
    close_final = u == v or u.rstrip("g") == v.rstrip("g")
    if close_initial and close_final:
        return .25
    if u == v:
        return .55
    if close_initial and (u.lstrip("iu") == v.lstrip("iu") or u[:1] == v[:1]):
        return .65
    return 1.


def align(query, sounds):
    """Weighted edit distance to a substring, with token offsets for playback."""
    previous = [(i * .85, 0, 0) for i in range(len(query)+1)]
    best = (float("inf"), 0, 0, 0)
    for i, sound in enumerate(sounds):
        current = [(0., i+1, 0)]
        for j, expected in enumerate(query, 1):
            a, b, c = previous[j]
            d, e, f = current[-1]
            g, h, k = previous[j-1]
            current.append(min((a+.4,b,c), (d+.85,e,f),
                               (g+difference(sound,expected),h,k-int(sound==expected))))
        distance, start, negative_exact = current[-1]
        candidate = (distance, negative_exact, start, i)
        if i-start+1 >= max(3,len(query)//2) and candidate < best:
            best = candidate
        previous = current
    distance, negative_exact, start, end = best
    return 1-distance/len(query), -negative_exact, start, end


def search(db, text, library_id):
    query = syllables(text[:500])
    if not 4 <= len(query) <= 80:
        raise ValueError("请输入 4～80 个汉字的歌词，太短容易误匹配。")
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='speech_segments'").fetchone():
        return []
    scope, params = index.library_filter(library_id)
    rows = db.execute("""
        SELECT f.video_id,f.start,f.end,f.text,v.name,v.relative_path,v.present,s.identity,s.directory
        FROM speech_segments f JOIN speech_tasks t ON t.video_id=f.video_id
        JOIN videos v ON v.id=f.video_id JOIN sources s ON s.id=v.source_id
        WHERE t.fingerprint=v.fingerprint AND t.version=?
    """ + scope + " ORDER BY f.video_id,f.start,f.end", (speech.VERSION,*params))
    best = {}
    window = deque()
    current = None
    last_end = 0.
    for row in rows:
        if row["video_id"] != current:
            current = row["video_id"]
            window.clear()
            last_end = 0.
        # The speech index also stores overlapping context rows. Prefer individual utterances.
        if row["start"] < last_end:
            continue
        if row["start"] - last_end > 3:
            window.clear()
        last_end = row["end"]
        sounds = syllables(row["text"])
        if not sounds:
            continue
        window.append((row,sounds))
        while len(window)>1 and row["end"]-window[0][0]["start"]>max(22,len(query)*1.25):
            window.popleft()
        sequence = [sound for _, group in window for sound in group]
        score, exact, start, end = align(query, sequence)
        if score < .51 or exact < max(2,len(query)//4):
            continue
        owners = [part for part, group in window for _ in group]
        first,last = owners[start],owners[end]
        hit = dict(first)
        hit.update(end=last["end"], score=round(score,4), exact=score == 1,
                   text=" ".join(dict.fromkeys(part["text"] for part in owners[start:end+1])))
        prior = best.get(current)
        if prior is None or hit["score"]>prior["score"]:
            best[current]=hit
    hits = sorted(best.values(), key=lambda hit:(-hit["score"],hit["start"]))
    if hits:
        hits = [hit for hit in hits[:8] if hit["score"]>=hits[0]["score"]-.16]
    for hit,(path,available) in zip(hits,index.match_locations(hits),strict=True):
        hit.update(path=path,available=available)
        for field in ("identity","directory","relative_path","present"):
            del hit[field]
    return hits
