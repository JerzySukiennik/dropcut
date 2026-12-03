"""Dropcut director: Claude plans the concept, picks footage, cuts the edit on the beat grid and reviews the render."""
import json

import llm
from llm import BOOL, NUM, STR, arr, enum, obj
from music import unit_time

GRADE = enum('cold', 'vivid', 'film', 'warm', 'bw', 'clean')
LAYOUT = enum('full', 'square', 'tall')
MOVES = ['hold', 'push_in', 'pull_out', 'drift', 'punch_in', 'punch_out', 'whip_l', 'whip_r', 'whip_up', 'whip_down']
FX = ['flash', 'shake', 'bw', 'rgb', 'glow', 'dim', 'xfade', 'fade_in', 'fade_out']
TRANS = ['cut', 'zoom', 'flash', 'whip_l', 'whip_r', 'whip_up', 'whip_down', 'spin']
STYLES = ['caption', 'tag', 'impact', 'title', 'bar']

ROLE = """You are the director and editor inside Dropcut, an automatic short-form video editor. The user gives one line of \
direction (or a pile of their own photos and clips) and gets back a finished vertical video for YouTube Shorts, TikTok and \
Instagram Reels. You make every creative call a skilled human editor would make: what the video is about, what footage to \
look for, which song, which shots in which order, where the cuts fall, what the text says. The user never sees your reasoning, \
only the video, so the bar is the work itself: it should look like it was cut by someone with taste, not assembled by a \
script. All on-screen text is in English, whatever language the user writes in. The user handles rights to footage and \
music themselves, so choose the best material, not the safest."""

MODES = {
    'edit': """MODE: EDIT. This is the fan-edit format: a short setup, then a song drop with fast cuts locked to the beat, \
camera punches, flashes and a hard colour grade. Typical length 12 to 30 seconds. It lives or dies on the song (a recognisable \
track with a build-up and an unmistakable drop), on how striking each shot is, and on a simple idea that reads in two \
seconds (a hero, a comparison, a comeback, X gets outclassed by Y).""",
    'film': """MODE: FILM. This is a properly edited short film or reel, not a fan edit: a small story told with well-chosen \
shots, pacing that breathes, and music as a bed under the pictures (or no music at all, if the original sound carries it). \
Typical length 20 to 60 seconds. No beat-flash gimmicks. It should feel like a good travel reel, a product film or a \
documentary teaser: an opening image that sets the place, a build, a high point, a closing image.""",
}

RESEARCH = """Before planning, look up what you need on the web. Keep it quick (a few searches) and return short notes, not \
an essay:
1. Facts that make the footage search precise: exact names of the missions, people, events, models, places or scenes the \
idea refers to, and which moments are the iconic ones.
2. Which songs or audios are actually used in popular edits or reels about this subject or this kind of idea right now, and \
any song tied to the subject itself (a film's theme, an artist linked to the person). Name specific tracks and versions \
(for example "slowed" if that is the version people use).
3. Anything that would make a viewer who knows the subject say the editor got it right."""

WORDS = """ON-SCREEN TEXT
Real edits carry almost no written copy, and nothing makes a video look machine-made faster than a line that sounds like \
an advert. Text on screen is only ever one of these:
1. A word or phrase the user asked to see, spelled exactly as they wrote it.
2. Words that are actually heard: a line of dialogue from a shot that keeps its sound, or the lyric the song sings at that \
moment. Only when you are certain of the exact words.
3. A plain label of what is on screen, the way a fan tags a shot: a name, a model, a mission, a place, a year ("SATURN V", \
"APOLLO 11, 1969", "STARBASE, TEXAS"). One to four words, no verb, no opinion.
4. For an idea that is a joke or a flex, one `bar`: a single line above the picture in the voice of the person posting it, \
typed the way people type under videos (casual, slang, sentence case, lower effort than proper writing, one emoji at the \
end if it fits, like "Bro made him talk 💀"). At most one per video. The example shows the register; never reuse it.
Never write narration, commentary, taglines or slogans. No sentence that ends in a full stop, no "X: Y" punchline, no \
dramatic two- or three-word statement ("It landed.", "It came back.", "Built to fly once", "Then everything changed"), no \
rhetorical question, no moral or closing line. If a line could appear in an advert or a film trailer, delete it. When in \
doubt use no text: a strong cut carrying only the creator tag is normal, and many of the best edits have no text at all."""

CONCEPT = obj({
    'title': STR, 'premise': STR,
    'story': arr(obj({'part': STR, 'role': enum('intro', 'turn', 'drop', 'scene', 'outro'), 'shows': STR})),
    'captions': arr(obj({'text': STR, 'style': enum(*STYLES), 'where': STR})),
    'video_queries': arr(obj({'q': STR, 'part': STR})),
    'image_queries': arr(obj({'q': STR, 'part': STR})),
    'songs': arr(obj({'query': STR, 'why': STR})), 'song_fixed': BOOL,
    'music': BOOL, 'grade': GRADE, 'layout': LAYOUT, 'intro_seconds': NUM, 'body_seconds': NUM,
})

PICKS = obj({'picks': arr(obj({'id': STR, 'part': STR, 'why': STR}))})

EDL = obj({
    'layout': LAYOUT, 'grade': GRADE,
    'segments': arr(obj({
        'clip': STR, 'start': NUM, 'units': NUM, 'speed': NUM, 'ramp': enum('none', 'fast_in', 'slow_in'),
        'move': enum(*MOVES), 'trans': enum(*TRANS), 'energy': NUM, 'focus_x': NUM, 'focus_y': NUM, 'fx': arr(enum(*FX)),
        'keep_audio': BOOL, 'why': STR})),
    'texts': arr(obj({'text': STR, 'sub': STR, 'style': enum(*STYLES), 'face': enum('sans', 'italic', 'serif'), 'at_unit': NUM, 'units': NUM,
                      'accent': arr(STR), 'color': enum('red', 'green', 'purple', 'gold', 'blue', 'white')})),
    'notes': STR,
})

SOURCES = obj({'sources': arr(obj({'sid': STR, 'trim_left': NUM, 'trim_top': NUM, 'trim_right': NUM, 'trim_bottom': NUM,
                                   'quality': NUM, 'note': STR}))})

REVIEW = obj({'verdict': STR, 'fixes': arr(obj({
    'segment': NUM, 'problem': STR, 'action': enum('refocus', 'replace', 'calm', 'remove_text'),
    'focus_x': NUM, 'focus_y': NUM, 'clip': STR, 'start': NUM}))})


def research(prompt, mode):
    try:
        return llm.ask(ROLE, f"{MODES[mode]}\n\nThe user's direction:\n{prompt}\n\n{RESEARCH}", effort='low', max_tokens=6000, tools=[llm.SEARCH])
    except Exception as e:
        return f'(web research unavailable: {e})'


def concept(prompt, mode, notes, song=None, media=None):
    parts = [{'type': 'text', 'text': f"{MODES[mode]}\n\nThe user's direction:\n{prompt or '(none: build it from the media alone)'}"}]
    if notes:
        parts.append({'type': 'text', 'text': f'Research notes:\n{notes}'})
    if media:
        parts.append({'type': 'text', 'text': "The user supplied their own media. Thumbnails of every usable moment follow. Build the idea from "
                      "what is actually there; you do not have to use all of it. Leave video_queries and image_queries empty unless the "
                      "direction clearly asks for extra material from the web."})
        parts += [llm.image(p) for p in media['sheets']]
    ask = """Plan the video.
- title: a working title. premise: the idea in one sentence, as a viewer would describe it.
- story: the parts in order, each with what it shows. For an edit: intro, usually a turn, then the drop. For a film: scenes.
- captions: the on-screen text, written out, following ON-SCREEN TEXT below. An empty list is a good answer.
- video_queries: 4 to 8 YouTube searches that will find the raw material, each tied to a story part. Aim for clean, \
high-quality source footage (official channels, 4K, "no commentary", "raw footage", "cinematic", b-roll), not other \
people's edits, reaction videos, news segments with tickers or podcasts. Be specific: name the mission, the scene, the car. \
For a person or a fictional character the best material is what editors call a scenepack: a long upload of clean, \
text-free clips of that character, cut for editing. Search for it by that word in at least half of the queries \
("<name> scenepack 4K", "<name> scene pack 1080p", "<name> clips for edits", "<name> twixtor scenepack") and add the one \
or two specific iconic scenes.
- image_queries: 0 to 4 Wikimedia Commons searches, only for things that are stills by nature (a logo, a portrait, a poster).
- songs: 3 to 5 options, best first, as YouTube search strings that will return the right audio (artist, title and version). \
For an edit, every option needs a clear build-up and drop. For a film, pick a bed that fits the mood and does not fight \
the pictures."""
    if song:
        ask += f'\nThe user asked for this song: {song}'
    ask += """
- song_fixed: true when the user named a song (in their direction or as a request). That song is then the only choice: \
every entry in `songs` is a different search string for that same track (the version people actually use in edits \
first, then the official audio, then a lyrics upload), never a different song.
- music: false only for a film that is better with its own sound alone.
- grade: cold (desaturated, hard contrast, the classic fan-edit look), vivid (saturated with glow, for space, neon, nature), \
film (soft teal and orange), warm, bw, clean (natural, for films).
- layout: full fills the 9:16 frame (immersive footage, tall subjects), square is a centred 1:1 window on black (the classic \
fan-edit look, keeps more of a wide shot, good for film and TV scenes), tall is 4:5.
- intro_seconds: how long the setup before the drop should run (edit only; 0 for a film). body_seconds: for an edit the \
length after the drop, for a film the whole running time."""
    parts.append({'type': 'text', 'text': f'{ask}\n\n{WORDS}'})
    return llm.ask(ROLE, parts, CONCEPT, effort='medium', max_tokens=12000)


def pick_videos(con, found, limit=6, minutes=22):
    lines = []
    for q in found:
        lines.append(f"\nQuery \"{q['q']}\" (for: {q['part']})")
        lines += [f"  {v['id']} | {v['duration']:.0f}s | {v['views']} views | {v['channel']} | {v['title']}" for v in q['results']]
    text = f"""Premise: {con['premise']}
Story: {json.dumps(con['story'])}

These are YouTube search results for your queries. Pick the videos to download and cut from: at most {limit} videos and \
about {minutes} minutes in total, covering every story part. Prefer clean source footage in high quality from official or \
enthusiast channels; scenepacks (clean clip collections made for editors) are ideal for people and characters. Avoid \
finished edits, compilations with burned-in text, reaction videos, shorts with captions, news segments and anything that \
is mostly a talking head. Shorter focused videos beat long streams. Use the ids exactly \
as written.
{chr(10).join(lines)}"""
    return llm.ask(ROLE, text, PICKS, effort='low', max_tokens=4000)['picks']


def inspect(cat, sheet):
    text = """These are three frames from each source video you will cut from, labelled with the source letter. Before cutting, mark \
what has to be cropped away so no shot carries someone else's graphics: burned-in timelines, telemetry bars, tickers, \
channel logos, subtitles baked into the picture, black letterbox or pillarbox bars. For each source give the fraction of \
the frame to trim from each edge (0 if clean; 0.12 trims the bottom 12 percent). Trim only what is needed, the picture \
gets tighter with every cut. Also rate picture quality from 1 (soft, blocky) to 5 (crisp) and add a short note."""
    return llm.ask(ROLE, [llm.image(sheet), {'type': 'text', 'text': text}], SOURCES, effort='low', max_tokens=4000)['sources']


def craft(mode, grid, has_music):
    U, D, unit = len(grid['times']) - 1, grid['drop_unit'], grid['unit']
    total = grid['times'][-1]
    head = f"""THE TIMELINE
Time is counted in units. One unit is {unit:.2f} s ({'one beat of the song' if has_music else 'there is no music, so this is just a grid'}). \
The video is exactly {U} units long ({total:.1f} s). Segments play back to back from unit 0 and their `units` must add up to {U}. \
Use whole units, or 0.5 for a quick double cut."""
    if mode == 'edit':
        head += f"""
The drop of the song is at unit {D}: a segment has to start exactly there. Units 0 to {D} are the setup, units {D} to {U} are the drop.
Strong beats (bar starts) are at units {', '.join(str(u) for u in grid['strong'] if u >= D)}.

HOW GOOD EDITS ARE BUILT (measured from popular ones)
- Setup: few, longer shots (2 to 6 units each), calm camera (push_in, pull_out, drift, hold) at energy 0.3 to 0.6, \
joined by `cut`. No flashes here.
- The turn: the last 1 or 2 units before the drop. Hold one strong image, or cut to BLACK, so the drop lands as a \
release. If the user asked for a word on screen, this is where it slams in as `impact`.
- The drop: one shot per unit at energy 0.8 to 1. Open with the strongest three shots you have. `move` is what the \
camera does during the shot (push_in and pull_out ease, punch_in and punch_out are the same zoom at constant speed, \
which suits half-second shots); keep one for a run of about four shots, then switch. `trans` is how the shot arrives. \
`zoom` is the signature of the genre: the outgoing shot accelerates into a blurred zoom and the new one settles out of \
it, so the cut feels like one motion; use it for most of the drop. `flash` is a hard cut with an exposure pop that keeps \
a face crisp; use it for runs of calm close-ups. A whip (`whip_l`, `whip_r`, `whip_up`, `whip_down`) slides through a \
blur; use a single one to break a run, in the direction things move in the picture. `spin` is a rare accent, twice at \
most. The picture also pulses on every beat by itself. The `flash` effect in `fx` (a white hit) goes on the first shot \
of the drop and then on a bar start every 4 to 8 units, never on neighbouring shots. At the end of an 8-unit phrase you may use two 0.5-unit shots or hold one shot for 2 units. `bw` and `rgb` are \
spices: at most two shots each.
- The last shot holds 2 to 4 units on a push_in with `fade_out`.
- Speed sells the cut. Action reads best with ramp fast_in at speed 1.3 to 2 (it enters fast and settles); a hero moment \
(a touchdown, a look to camera) reads best slowed to 0.4 to 0.7. Mix them.
- Never reuse a moment in the drop unless repetition is the point."""
    else:
        head += f"""
{'Bar starts are at units ' + ', '.join(str(u) for u in grid['strong']) + '. Cuts feel right on them.' if has_music else ''}

HOW A GOOD SHORT FILM IS CUT
- It is a story, not a slideshow: an opening image that sets the place (2 to 3 s), a build through varied shots, one high \
point, a closing image that lets it land. Vary scale (wide, medium, detail) and avoid two similar frames in a row.
- Shots run {max(2, round(1.5 / unit))} to {max(4, round(5 / unit))} units. Let a good shot breathe; cut earlier when nothing is happening. Place cuts on bar \
starts where you can.
- Camera is gentle: push_in, pull_out, drift or hold at energy 0.2 to 0.5. No punches, shake or flashes.
- `trans` is `cut` almost everywhere. Use `xfade` in `fx` (a dissolve into this shot) only for a jump in time or place, at \
most one `whip` where two shots share a direction of motion, `fade_in` on the first shot, `fade_out` on the last.
- Speed is 1 by default; slow a highlight to 0.5. keep_audio true on shots whose own sound matters (speech, an engine, a crowd).
- Text is rare: at most a `title` near the start that is a plain label (the place, the subject, a date) and a label \
where the viewer needs to know what they are looking at."""
    head += """

SHOT CHOICE
Each thumbnail on the sheets is the middle frame of one moment, labelled with its id and length. Pick moments with a clear \
subject, strong composition and real motion or scale. When the video is about a person or a character, the drop lives \
on the face: tight, well-lit close-ups where the hero looks toward the camera, smiles, smirks or makes a signature \
gesture (the table lists `face`, the height of the face as a share of the frame; 0.3 and up is a close-up). Leave out \
dark or murky shots, backs of heads, wide rooms and shots where someone else fills the frame. Skip anything with burned-in subtitles, channel logos, tickers, \
split screens, charts, talking heads or heavy compression. Neighbouring shots should either contrast (wide then tight, \
dark then bright) or match (same direction of motion). The moment table lists `room`: how many seconds of continuous \
shot are available from the moment's start. A segment uses units x unit length x speed seconds of source, beginning \
`start` seconds into the moment; keep that inside `room`. Use clip "BLACK" for a black frame. Images have no time; give \
them a slow push_in or pull_out.

FRAMING
In the full layout only about the middle third of a 16:9 source survives the vertical crop, so focus_x matters a lot: it \
is the horizontal centre of the crop window, 0 the left edge and 1 the right edge. Read the subject's position off the \
thumbnail and set it for every segment (a rocket standing at the right third is about 0.68). focus_y works the same way \
for sources taller than the frame; otherwise leave 0.5.

TEXT
`at_unit` is when a text appears and `units` how long it stays. caption: a small glowing line that lights up word by \
word, at most 7 words, on screen at least 1.5 s, one at a time; `color` tints its glow and one or two words listed in \
`accent` take the colour fully. tag: a name tag, the name in `text` and an optional small second line in `sub` (the show, \
the team, the year), placed when that person first appears. impact: one huge word (two at most) for 1 to 2 units, right \
before or exactly on the drop. title: a clean film title. bar: a white strip with a line above the picture. `face` picks \
the caption lettering: sans (bold grotesk, the default), italic (bold slanted, sporty and aggressive), serif (elegant \
italic, for calm, romantic or luxury ideas). Leave `sub` empty when unused. Text is rendered in capitals for caption, \
tag and impact. The plan's captions were drafted earlier: keep only the ones that \
obey the rules below, and `texts` may be empty.

""" + WORDS + """

Return the cut. `why` is three to six words per segment. `notes` is one or two sentences on the idea of the cut."""
    return head


def table(cat):
    rows = []
    for m in cat['moments']:
        if m['kind'] == 'image':
            rows.append(f"{m['id']} | image | {m['title'][:60]}")
        else:
            rows.append(f"{m['id']} | {m['dur']:.1f}s | room {max(m['dur'], m['shot_end'] - m['start']):.1f}s | motion {m['motion']:.2f}"
                        + (f" | face {m['face']:.2f}" if m.get('face') else '') + f" | {m['title'][:60]}")
    return '\n'.join(rows)


def direct(prompt, mode, con, cat, grid, has_music, feedback=None, previous=None):
    parts = [{'type': 'text', 'text': f"{MODES[mode]}\n\nThe user's direction:\n{prompt or '(none)'}\n\nYour plan:\n{json.dumps(con, indent=1)}"}]
    parts.append({'type': 'text', 'text': 'Thumbnail sheets of every available moment:'})
    parts += [llm.image(p) for p in cat['sheets']]
    parts.append({'type': 'text', 'text': f'Moment table:\n{table(cat)}'})
    parts.append({'type': 'text', 'text': craft(mode, grid, has_music)})
    if previous and feedback:
        parts.append({'type': 'text', 'text': f"Your previous cut:\n{json.dumps(previous)}\n\nThe user watched it and said:\n{feedback}\n\n"
                      "Recut it to answer that. Keep what was not criticised."})
    return llm.ask(ROLE, parts, EDL, effort='high', max_tokens=40000)


def resolve(edl, cat, grid, mode, audio=None, watermark=None, fps=60, crops=None):
    moms = {m['id']: m for m in cat['moments']}
    crops = crops or {}
    U = len(grid['times']) - 1
    segs, u = [], 0.0
    for s in edl['segments']:
        if u >= U - 0.01:
            break
        n = max(0.5, round(float(s.get('units', 1)) * 2) / 2)
        n = min(n, U - u)
        m = moms.get(s['clip'])
        t0, t1 = unit_time(grid, u), unit_time(grid, u + n)
        d = t1 - t0
        fx = [f for f in s.get('fx', []) if f in FX]
        seg = {'t0': round(t0, 4), 't1': round(t1, 4), 'move': s.get('move', 'hold') if s.get('move') in MOVES else 'hold',
               'energy': min(1.0, max(0.15, float(s.get('energy', 0.6)))), 'clip': s['clip'], 'units': n,
               'focus': [min(1.0, max(0.0, float(s.get('focus_x', 0.5)))), min(1.0, max(0.0, float(s.get('focus_y', 0.5))))],
               'fx': [f for f in fx if f not in ('xfade', 'fade_in', 'fade_out')]}
        if 'xfade' in fx and segs:
            seg['xfade'] = min(0.45, d * 0.5)
        if 'fade_in' in fx:
            seg['fade_in'] = min(0.4, d * 0.5)
        if 'fade_out' in fx:
            seg['fade_out'] = min(0.5, d * 0.6)
        if m is None:
            seg.update(kind='black', src='')
        elif m['kind'] == 'image':
            seg.update(kind='image', src=m['src'], fit='contain' if m['title'].lower().find('logo') >= 0 else 'cover')
            if seg['move'] in ('hold',):
                seg['move'] = 'push_in'
        else:
            speed = min(3.0, max(0.25, float(s.get('speed', 1.0))))
            room = max(m['dur'], m['shot_end'] - m['start'])
            start = min(max(0.0, float(s.get('start', 0.0))), max(0.0, room - 0.3))
            tail = seg.get('xfade', 0) + 0.05
            need = (d + tail) * speed
            if start + need > room:
                start = max(0.0, room - need)
                if start + need > room:
                    speed = max(0.25, room / (d + tail))
            if s.get('trans') in TRANS and (segs or s.get('trans') == 'cut'):
                seg['trans'] = s['trans']
            seg.update(kind='video', src=m['src'], src_in=round(m['start'] + start, 3), speed=round(speed, 3),
                       ramp=s.get('ramp', 'none') if s.get('ramp') in ('none', 'fast_in', 'slow_in') else 'none')
            if s.get('keep_audio') and abs(speed - 1) < 0.01 and seg['ramp'] == 'none':
                seg['keep_audio'] = 0.9 if audio is None else 0.75
            if m['src'] in crops:
                seg['crop'] = crops[m['src']]
        if s.get('_locked'):
            seg['focus_locked'] = True
        segs.append(seg)
        u += n
    if segs and u < U - 0.01:
        segs[-1]['t1'] = round(unit_time(grid, U), 4)
    if mode == 'edit' and grid['drop_unit'] > 0:
        for seg in segs:
            if abs(seg['t0'] - grid['times'][grid['drop_unit']]) < 0.02:
                seg['drop'] = True
                if 'flash' not in seg['fx']:
                    seg['fx'].append('flash')
    texts = []
    for t in edl.get('texts', []):
        a = float(t.get('at_unit', 0))
        n = max(1.0, float(t.get('units', 2)))
        if a >= U or not t.get('text', '').strip():
            continue
        texts.append({'text': t['text'].strip(), 'style': t.get('style', 'caption'), 't0': round(unit_time(grid, a), 4),
                      't1': round(unit_time(grid, min(U, a + n)), 4), 'accent': t.get('accent', []), 'color': t.get('color', 'white'),
                      'sub': (t.get('sub') or '').strip() or None, 'face': t.get('face', 'sans')})
    tl = {'size': [1080, 1920], 'fps': fps, 'mode': mode, 'layout': edl.get('layout', 'full'), 'grade': edl.get('grade', 'clean'),
          'duration': round(grid['times'][-1], 4), 'segments': segs, 'texts': texts, 'watermark': watermark}
    if mode == 'edit' and audio:
        D, pulse = max(0, grid['drop_unit']), []
        for u in range(U):
            t = grid['times'][u]
            pulse.append([round(t, 4), 0.35 if u < D else (1.0 if (u - D) % 4 == 0 else 0.7)])
            if u >= D:
                pulse.append([round((t + grid['times'][u + 1]) / 2, 4), 0.4])
        tl['pulse'] = pulse
        tl['sting'] = 1.15 if tl['duration'] > 9 else 0
    if audio:
        tl['audio'] = {'path': audio, 'start': grid['start'], 'gain': 0.95 if mode == 'edit' else 0.8,
                       'fade_in': 0.06 if mode == 'edit' else 0.6, 'fade_out': 0.35 if mode == 'edit' else 1.2}
    return tl


def measured(s):
    out = ''
    if s.get('drop'):
        out += ' | FIRST SHOT OF THE DROP'
    if s.get('contrast', 99) < 14:
        out += ' | measured: low contrast, may read as empty'
    if s.get('blown', 0) > 0.28:
        out += f" | measured: {s['blown'] * 100:.0f}% of this crop is blown-out white"
    if s.get('dark', 0) > 0.8:
        out += f" | measured: {s['dark'] * 100:.0f}% of this crop is near black"
    return out


def review(prompt, mode, tl, frames, cat):
    listing = '\n'.join(f"{i} | {s['clip']} | {s['t0']:.2f}-{s['t1']:.2f}s | {s['move']} | focus {s['focus'][0]:.2f},{s['focus'][1]:.2f}" + measured(s)
                        for i, s in enumerate(tl['segments']))
    parts = [{'type': 'text', 'text': f"{MODES[mode]}\n\nThe user's direction:\n{prompt or '(none)'}\n\nYou cut this video. Below is one "
              "rendered frame per segment (numbered), exactly as the viewer will see it, then the moment sheets you chose from."}]
    parts += [llm.image(p) for p in frames]
    parts.append({'type': 'text', 'text': 'Moment sheets:'})
    parts += [llm.image(p) for p in cat['sheets']]
    parts.append({'type': 'text', 'text': f"""Segments:
{listing}

Check the rendered frames like a strict editor watching the export before posting. The test for every shot: on a phone, \
in half a second, does the viewer know what they are looking at? The first shot of the drop is the most important frame \
of the whole video and must be an instantly readable hero image of the subject, never a haze, a flare or an empty sky; \
replace it if it is not. A measured note in the list (blown-out, near black, low contrast) means the shot very likely \
has to be replaced. Look for: the subject cut off or \
missing from the vertical crop (fix with refocus and a better focus_x / focus_y), a frame that is empty, murky, blurred \
or has burned-in text or logos from the source (fix with replace: another moment id and start), a setup shot whose camera \
move is too aggressive (calm), text that collides with the picture, says nothing, or reads like an advert, a trailer line \
or narration instead of a plain label or the user's own word (remove_text, segment = index of the segment it sits on). Only list real problems; an empty list is a fine answer. For refocus and replace fill the fields \
that apply and repeat the current values in the rest."""})
    return llm.ask(ROLE, parts, REVIEW, effort='medium', max_tokens=8000)


def apply_fixes(edl, fixes):
    segs = edl['segments']
    changed = 0
    for f in fixes:
        i = int(f.get('segment', -1))
        if not 0 <= i < len(segs):
            continue
        s = segs[i]
        if f['action'] == 'refocus':
            s['focus_x'], s['focus_y'] = f.get('focus_x', s.get('focus_x', 0.5)), f.get('focus_y', s.get('focus_y', 0.5))
            s['_locked'] = True
        elif f['action'] == 'replace' and f.get('clip'):
            s['clip'], s['start'] = f['clip'], f.get('start', 0.0)
            s['focus_x'], s['focus_y'] = f.get('focus_x', 0.5), f.get('focus_y', 0.5)
            s.pop('_locked', None)
        elif f['action'] == 'calm':
            s['move'], s['energy'] = 'push_in', 0.35
            s['fx'] = [x for x in s.get('fx', []) if x not in ('flash', 'shake', 'rgb')]
        elif f['action'] == 'remove_text':
            u0 = sum(x['units'] for x in segs[:i])
            u1 = u0 + s['units']
            keep = []
            for t in edl.get('texts', []):
                if u0 - 0.01 <= t['at_unit'] < u1:
                    continue
                if t['at_unit'] < u0 < t['at_unit'] + t['units']:
                    t['units'] = u0 - t['at_unit']
                keep.append(t)
            edl['texts'] = keep
        else:
            continue
        changed += 1
    return changed
