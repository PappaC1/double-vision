import streamlit as st
import requests
import pandas as pd
import re
from io import StringIO
from datetime import date, datetime


try:
    import pdfplumber
    HAS_PDFPLUMBER = True
except ImportError:
    HAS_PDFPLUMBER = False

st.set_page_config(page_title="HKJC & SA Racecard Hub", layout="wide")

DOMAIN = "hk" + "jc.com"
HKJC_GRAPHQL_URL = f"https://info.cld.{DOMAIN}/graphql/base/"




HKJC_QUERY = """
query racing($date: String, $venueCode: String, $raceNo: Int, $oddsTypes: [OddsType]) {
  raceMeetings(date: $date, venueCode: $venueCode) {
    id
    status
    venueCode
    date
    pmPools(oddsTypes: $oddsTypes, raceNo: $raceNo) {
      id
      status
      oddsType
      oddsNodes {
        combString
        oddsValue
        hotFavourite
      }
    }
  }
}
"""

def parse_float(val):
    try:
        return float(val)
    except (TypeError, ValueError):
        return None

def norm_horse_name(name: str) -> str:
    cleaned = re.sub(r"\([A-Z]{2,4}\)", "", str(name).upper())
    cleaned = re.sub(r"[^A-Z0-9\s]", "", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()

if "hk_saved_picks" not in st.session_state:
    st.session_state.hk_saved_picks = {}
if "sa_saved_picks" not in st.session_state:
    st.session_state.sa_saved_picks = {}
if "sa_formlines_bank" not in st.session_state:
    st.session_state.sa_formlines_bank = {}

def fetch_hkjc_race(race_date: str, venue: str, race_no: int):
    slash_date = race_date.replace("-", "/")
    card_url = (
        f"https://racing.{DOMAIN}/en-us/local/information/racecard"
        f"?racedate={slash_date}&Racecourse={venue}&RaceNo={race_no}"
    )

    headers = {
        "User-Agent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36",
        "Accept-Language": "en-US,en;q=0.9",
    }
    html_res = requests.get(card_url, headers=headers, timeout=15)
    html_res.raise_for_status()

    tables = pd.read_html(StringIO(html_res.text))

    card_df = None
    for tbl in tables:
        cols = [str(c).strip() for c in tbl.columns]
        if any("Horse No" in c for c in cols) and any("Jockey" in c for c in cols):
            card_df = tbl.copy()
            card_df.columns = cols
            break

    if card_df is None or card_df.empty:
        return None, f"No HKJC racecard published for {venue} R{race_no} on {race_date}."

    win_map, pla_map = {}, {}
    odds_status = ""
    try:
        payload = {
            "operationName": "racing",
            "variables": {
                "date": race_date,
                "venueCode": venue,
                "raceNo": race_no,
                "oddsTypes": ["WIN", "PLA"],
            },
            "query": HKJC_QUERY,
        }
        gql_headers = {
            "Content-Type": "application/json",
            "Origin": f"https://bet.{DOMAIN}",
            "Referer": f"https://bet.{DOMAIN}/",
            "User-Agent": headers["User-Agent"],
        }
        g_res = requests.post(HKJC_GRAPHQL_URL, json=payload, headers=gql_headers, timeout=10)
        if g_res.ok:
            data = g_res.json()
            meetings = data.get("data", {}).get("raceMeetings", [])
            if meetings:
                pools = {p["oddsType"]: p.get("oddsNodes", []) for p in meetings[0].get("pmPools", [])}
                for n in pools.get("WIN", []):
                    key = str(int(n["combString"])) if str(n.get("combString", "")).isdigit() else str(n.get("combString"))
                    win_map[key] = n
                for n in pools.get("PLA", []):
                    key = str(int(n["combString"])) if str(n.get("combString", "")).isdigit() else str(n.get("combString"))
                    pla_map[key] = n.get("oddsValue")
            if not win_map:
                odds_status = " (Pools closed or no live odds returned)"
        else:
            odds_status = f" (Odds API HTTP {g_res.status_code})"
    except Exception as e:
        odds_status = f" (Odds fetch blocked/failed: {type(e).__name__})"

    def get_col(row, keys, default="-", exclude=None):
        exclude = [e.lower() for e in (exclude or [])]
        for k in keys:
            for col_name in row.index:
                c_low = str(col_name).strip().lower()
                if any(ex in c_low for ex in exclude):
                    continue
                if k.lower() in c_low:
                    val = str(row[col_name]).strip()
                    if val and val.lower() != "nan":
                        return val
        return default

    rows = []
    for _, r in card_df.iterrows():
        raw_no = get_col(r, ["Horse No", "No."], "")
        no_match = re.match(r"^(\d+)", raw_no.strip())
        if not no_match:
            continue
        no_str = str(int(no_match.group(1)))
        horse_name = get_col(r, ["Horse"], "-", exclude=["no"])

        wgt = get_col(r, ["Wt", "Wgt"], "-")
        jockey = get_col(r, ["Jockey"], "-")
        draw = get_col(r, ["Draw", "Dr"], "-")
        trainer = get_col(r, ["Trainer"], "-")
        rtg = get_col(r, ["Rtg", "Rating"], "-")
        form = get_col(r, ["Last 6", "Runs"], "-")

        scratched = "SCR" in horse_name.upper() or "WITHDRAWN" in horse_name.upper()
        win_node = win_map.get(no_str, {})
        raw_win = win_node.get("oddsValue")
        win_num = None if scratched else parse_float(raw_win)
        win_val = "SCR" if scratched else (str(raw_win) if raw_win is not None else "-")
        pla_val = "SCR" if scratched else (str(pla_map[no_str]) if pla_map.get(no_str) is not None else "-")
        fav_flag = "🔥" if win_node.get("hotFavourite") and not scratched else ""

        rows.append({
            "No": int(no_str),
            "Draw": draw,
            "Horse": f"{horse_name} (Rtg {rtg}) {fav_flag}".strip(),
            "WIN": win_val,
            "WIN_NUM": win_num,
            "PLA": pla_val,
            "Wgt": wgt,
            "Jockey": f"{jockey} [{form}]",
            "Trainer": trainer,
            "Scratched": scratched,
        })

    if not rows:
        return None, f"Could not parse runners for {venue} R{race_no} on {race_date}."

    df = pd.DataFrame(rows).sort_values("No").reset_index(drop=True)
    meta = f"{venue} R{race_no} — HKJC Racecard ({race_date}){odds_status}"
    return df, meta


def parse_sa_text(raw_text: str) -> tuple[pd.DataFrame, str]:
    raw_lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
    upper_blob = raw_text.upper()

    # --- MODE A: Formgrids 'Formlines' Table ---
    if "COMING OUT TO WIN" in upper_blob or "FORM SOURCE" in upper_blob:
        form_rows = []
        current_meeting = ""
        header_re = re.compile(
            r"^(?P<date>\d{4}-\d{2}-\d{2})\s+(?P<venue>[A-Za-z\s]+?)\s+(?P<dist>\d{3,4})\b.*?(?P<pct>\d+(?:\.\d+)?%)\s+(?P<winner>[A-Z0-9\s\'\-\(\)\.]+)$"
        )
        runner_re = re.compile(
            r"^(?P<horse>[A-Z][A-Z0-9\s\'\-\(\)\.]{2,26}?)\s+"
            r"(?:(?:\d{1,2}\s+){0,2})"
            r"(?P<source>[A-Z][A-Z0-9\s\'\-\(\)\.]{2,26}?)\s+"
            r"(?P<fin>\d{1,2})\s+"
            r"(?P<lbh>\d+(?:\.\d+)?)\s+"
            r"(?P<dr>\d{1,2})\s+"
            r"(?P<wgt>\d{2}(?:\.\d)?(?:\*\d+(?:\.\d)?)?)$"
        )
        for ln in raw_lines:
            hm = header_re.match(ln)
            if hm:
                current_meeting = f"{hm.group('date')} {hm.group('venue').strip()} ({hm.group('dist')}m) — Winner: {hm.group('winner').strip()} [{hm.group('pct')}]"
                continue
            rm = runner_re.match(ln)
            if rm:
                wgt_clean = parse_float(rm.group("wgt").split("*")[0]) or 0.0
                form_rows.append({
                    "Horse": rm.group("horse").strip(),
                    "Form Source": rm.group("source").strip(),
                    "Fin": int(rm.group("fin")),
                    "LBH": float(rm.group("lbh")),
                    "Draw": int(rm.group("dr")),
                    "Wgt": wgt_clean,
                    "Ref Race": current_meeting or "-",
                })
        if form_rows:
            df = pd.DataFrame(form_rows).drop_duplicates().reset_index(drop=True)
            df.insert(0, "No", range(1, len(df) + 1))
            return df, "Formgrids Formlines"

    
    # --- MODE B: Formgrids 'Racecard' (Mobile & Desktop Anchor Parser) ---
    flat_blob = re.sub(r"\s+", " ", raw_text)
    anchor_re = re.compile(
        r"(?P<prefix>(?:^|\s|\.\d{1,3})\d{1,2}\s+[A-Z][A-Z0-9\'\-\(\)\s]{1,35}?)\s+"
        r"(?P<days>\d{1,3})\s+"
        r"(?:(?P<mr>\d{2,3})(?:\s*\((?P<hfm>\d{2,3})\))?\s*)?"
        r"(?P<age_sex>\d{1,2}\s*[fcgshmFCGSHM])\s+"
        r"(?:(?P<equip>[A-Z]{1,4}(?:\s+[A-Z]{1,4})?)\s+)?"
        r"(?P<wgt>\d{2}(?:\.\d)?)(?:\s*-\d(?:\.\d)?)?\s+"
        r"(?P<draw>\d{1,2})\s+"
        r"(?P<trainer>(?:[A-Z]\s+){1,2}[A-Z][a-zA-Z\.\'\-]+|[A-Z][a-zA-Z\.\'\-]+\s+(?:V'D\s+|Van\s+|De\s+|Du\s+|Le\s+|Mc|Mac)?[A-Z][a-zA-Z\.\'\-]+)\s+"
        r"(?P<jockey>(?:[A-Z]\s+){1,2}[A-Z][a-zA-Z\.\'\-]+|[A-Z][a-zA-Z\.\'\-]+(?:\s+(?:Van\s+|De\s+|Du\s+|Le\s+|V'D\s+)?[A-Z][a-zA-Z\.\'\-]+){1,2}|Scratched|SCR)"
        r"(?P<claim>\s*-\d(?:\.\d)?)?"
    )

    fg_rows = []
    for m in anchor_re.finditer(flat_blob):
        prefix = m.group("prefix").strip()
        # Strip leading form-digit fragments (e.g. '.8011 WEST MONROE' -> '11', 'WEST MONROE')
        prefix = re.sub(r"^\.\d{1,3}", "", prefix).strip()
        hm = re.match(r"^(?P<no>\d{1,2})\s+(?P<horse>.+)$", prefix)
        if not hm:
            continue
        no = int(hm.group("no"))
        if no < 1 or no > 24:
            continue

        horse_name = hm.group("horse").strip()
        mr_val = int(m.group("mr")) if m.group("mr") else 0
        hfm_val = m.group("hfm")
        mr_display = f"{mr_val} ({hfm_val})" if (mr_val and hfm_val) else (str(mr_val) if mr_val else "-")

        jockey_clean = re.sub(r"-\d*(?:\.\d)?$", "", m.group("jockey")).strip()
        if m.group("claim"):
            jockey_clean = f"{jockey_clean} ({m.group('claim').strip()})"

        is_scr = "SCRATCHED" in jockey_clean.upper() or "SCRATCHED" in horse_name.upper()
        if is_scr and "(SCR)" not in horse_name:
            horse_name = f"{horse_name} (SCR)"

        fg_rows.append({
            "No": no,
            "Draw": m.group("draw"),
            "Horse": horse_name,
            "Days": int(m.group("days")),
            "MR": mr_val,
            "MR (HFM)": mr_display,
            "Wgt": m.group("wgt"),
            "Equip": (m.group("equip") or "-").strip(),
            "Trainer": m.group("trainer").strip(),
            "Jockey": jockey_clean,
            "Odds": "-",
            "Jockey / Trainer / Notes": f"J: {jockey_clean} | T: {m.group('trainer').strip()}",
        })

    if fg_rows:
        df = pd.DataFrame(fg_rows).drop_duplicates(subset=["No"]).sort_values("No").reset_index(drop=True)
        return df, "Formgrids Racecard"
   

    # --- MODE C: Computaform PDF & Generic Racecard Fallback ---
    rows = []
    cf_pattern = re.compile(
        r"^\s*(?P<no>\d{1,2})[\.\)\s]+(?P<horse>[A-Z][A-Z0-9\s\'\-\(\)\.]{2,26}?)\s+"
        r"\((?P<draw>\d{1,2})\)\s+(?P<wgt>\d{2}(?:\.\d)?)(?:\s+(?P<mr>\d{2,3}))?(?:\s+(?P<rest>.*))?$"
    )
    for line in raw_lines:
        if any(skip in line.upper() for skip in ["COPYRIGHT", "FORMGRIDS", "PRIVACY", "COOKIE", "DISCLAIMER", "ADVERTISE"]):
            continue
        m = cf_pattern.match(line)
        if m and 1 <= int(m.group("no")) <= 24:
            mr = int(m.group("mr")) if m.group("mr") else 0
            rest = (m.group("rest") or "").strip()
            odds_match = re.search(r"(\d+/\d+|\d+\.\d{1,2})\s*$", rest)
            rows.append({
                "No": int(m.group("no")),
                "Draw": m.group("draw"),
                "Horse": re.sub(r"\s+", " ", m.group("horse")).strip(),
                "Days": "-",
                "MR": mr,
                "MR (HFM)": str(mr) if mr else "-",
                "Wgt": m.group("wgt"),
                "Equip": "-",
                "Trainer": "-",
                "Jockey": "-",
                "Odds": odds_match.group(1) if odds_match else "-",
                "Jockey / Trainer / Notes": (rest[:odds_match.start()].strip() if odds_match else rest) or "-",
            })

    if rows:
        return pd.DataFrame(rows).drop_duplicates(subset=["No"]).sort_values("No").reset_index(drop=True), "SA Racecard"

    # --- MODE D: Individual Horse Past Runs ---
    past_run_re = re.compile(
        r"^(?P<trk>[A-Z]{1,3})\s+(?P<days>\d+)\s+(?P<dt>\d{2}\.\d{2}\.\d{2})\s+"
        r"(?P<going>[A-Z]+)\s+(?P<cls>\S+)\s+(?P<dist>\d{3,4})\s+(?P<jock>.+?)\s+"
        r"(?P<wgt>\d{2}(?:\.\d)?)\s+(?P<equip>[A-Z-]+)\s+(?P<dr>\d{1,2})\s+"
        r"(?P<pos_400>-?\d+)\s+(?P<fin>\d{1,2})\s+(?P<lbh>\d+(?:\.\d+)?)$"
    )
    past_rows = []
    for i, ln in enumerate(raw_lines):
        pm = past_run_re.match(ln)
        if pm:
            next_ln = raw_lines[i + 1] if i + 1 < len(raw_lines) else "-"
            past_rows.append({
                "No": len(past_rows) + 1,
                "Draw": pm.group("dr"),
                "Horse": f"{pm.group('dt')} {pm.group('trk')} {pm.group('dist')}m",
                "Days": int(pm.group("days")),
                "MR": 0,
                "MR (HFM)": f"Fin {pm.group('fin')} ({pm.group('lbh')}L)",
                "Wgt": pm.group("wgt"),
                "Equip": pm.group("equip"),
                "Trainer": "-",
                "Jockey": pm.group("jock"),
                "Odds": "-",
                "Jockey / Trainer / Notes": next_ln,
            })

    if past_rows:
        return pd.DataFrame(past_rows), "Horse Past Runs"

    return pd.DataFrame(), "Unknown"

    
st.title("🏇 Dual Racecard Hub: HK & South Africa")
tab_hk, tab_sa = st.tabs(["🇭🇰 Hong Kong (Live HKJC)", "🇿🇦 South Africa (Parser & Formlines)"])

with tab_hk:
    col1, col2, col3, col4 = st.columns([2, 1, 1, 2])
    with col1:
        hk_date = st.date_input("Race Date", value=date.today(), key="hk_date")
    with col2:
        hk_venue = st.selectbox("Venue", ["ST", "HV"], key="hk_venue")
    with col3:
        hk_race_no = st.number_input("Race #", min_value=1, max_value=12, value=1, step=1, key="hk_race")
    with col4:
        auto_refresh = st.toggle("Auto-Refresh (30s)", value=True, key="hk_auto")
        refresh_sec = st.slider("Interval (sec)", 10, 120, 30, disabled=not auto_refresh, key="hk_int")

    with st.expander("🎯 Value / Overlay Filter", expanded=False):
        vcol1, vcol2 = st.columns(2)
        with vcol1:
            min_overlay = st.number_input("Min Overlay WIN Odds", 1.5, 100.0, 6.0, 0.5, key="hk_min_o")
        with vcol2:
            max_overlay = st.number_input("Max Overlay WIN Odds", 2.0, 200.0, 25.0, 1.0, key="hk_max_o")
        custom_raw = st.text_input("Custom Targets (e.g. 3:5.5, 7:10.0)", key="hk_targets")

    custom_targets = {}
    for item in custom_raw.split(","):
        if ":" in item:
            h_p, o_p = item.split(":", 1)
            if h_p.strip().isdigit() and parse_float(o_p.strip()) is not None:
                custom_targets[int(h_p.strip())] = parse_float(o_p.strip())

    @st.fragment(run_every=(refresh_sec if auto_refresh else None))
    def render_hk_fragment():
        t1, t2 = st.columns([3, 1])
        with t2:
            if st.button("🔄 Refresh Now", use_container_width=True, key="hk_ref_btn"):
                st.rerun(scope="fragment")
        try:
            d_str = hk_date.strftime("%Y-%m-%d")
            df, info = fetch_hkjc_race(d_str, hk_venue, int(hk_race_no))
            if df is None:
                st.warning(info)
                return

            def flag_runner(row):
                if row["Scratched"]:
                    return ""
                badges = []
                w, h_no = row["WIN_NUM"], row["No"]

                if w is not None:
                    if h_no in custom_targets and w >= custom_targets[h_no]:
                        badges.append(f"💎 Target ≥{custom_targets[h_no]}")
                    elif min_overlay <= w <= max_overlay:
                        badges.append("💰 Value")

                draw_str = str(row["Draw"]).strip()
                jockey_col = str(row["Jockey"])
                form_match = re.search(r"\[([^\]]+)\]", jockey_col)
                recent_form = form_match.group(1) if form_match else ""
                has_top3 = any(pos in ["1", "2", "3"] for pos in re.split(r"[/\-\s]+", recent_form))

                if draw_str.isdigit() and 1 <= int(draw_str) <= 5 and has_top3:
                    badges.append("⚡ Edge")

                return " | ".join(badges)

            df["Flag"] = df.apply(flag_runner, axis=1)
            with t1:
                st.subheader(info)
                st.caption(f"Last updated: {datetime.now().strftime('%H:%M:%S')}")

            only_flagged = st.toggle("Show Only Flagged Runners (⚡ / 💰)", value=False, key="hk_only_flagged")
            view_df = df[df["Flag"] != ""] if only_flagged else df
            if only_flagged and view_df.empty:
                st.info("No runners matched the current Edge / Value flags in this race.")
                view_df = df

            st.dataframe(
                view_df[["No", "Draw", "Horse", "WIN", "PLA", "Flag", "Wgt", "Jockey", "Trainer"]],
                use_container_width=True,
                hide_index=True,
            )



            
            st.divider()
            st.markdown("#### 📋 HK Quick Pick & Copy")
            active = df[~df["Scratched"]]
            opts = [f"#{r['No']} {r['Horse']} (WIN {r['WIN']})" for _, r in active.iterrows()]
            picked = st.multiselect("Top picks:", opts, default=[], key=f"hk_pick_{d_str}_{hk_venue}_{hk_race_no}")


            r_key = f"{hk_venue} R{hk_race_no}"
            line = f"{r_key} ({d_str}): " + (", ".join(picked) if picked else "None")

            b1, b2 = st.columns(2)
            with b1:
                if st.button("➕ Save HK Race", use_container_width=True, key="hk_save"):
                    st.session_state.hk_saved_picks[r_key] = line
                    st.success(f"Saved {r_key}")
            with b2:
                if st.button("🗑️ Clear HK Sheet", use_container_width=True, key="hk_clear"):
                    st.session_state.hk_saved_picks = {}
                    st.rerun(scope="fragment")
            st.code("\n".join(st.session_state.hk_saved_picks.values()) if st.session_state.hk_saved_picks else line, language="text")
        except Exception as e:
            st.error(f"HKJC fetch error: {e}")

    render_hk_fragment()

with tab_sa:
    bank_count = len(st.session_state.sa_formlines_bank)
    fbar1, fbar2 = st.columns([3, 1])
    with fbar1:
        if bank_count > 0:
            st.info(f"🔥 **Formlines Bank Active:** {bank_count} hot-form horse(s) stored for auto-matching.")
        else:
            st.caption("Tip: Paste a Formgrids 'Formlines' table first and save it to auto-flag hot-form runners on today's racecard.")
    with fbar2:
        if bank_count > 0 and st.button("🧹 Clear Bank", use_container_width=True):
            st.session_state.sa_formlines_bank = {}
            st.rerun()

    scol1, scol2, scol3 = st.columns([2, 2, 1])
    with scol1:
        sa_track = st.selectbox("SA Track", ["Fairview", "Turffontein", "Vaal", "Kenilworth", "Durbanville", "Greyville", "Scottsville"], key="sa_track")
    with scol2:
        sa_date = st.date_input("Meeting Date", value=date.today(), key="sa_date")
    with scol3:
        sa_race_no = st.number_input("Race #", min_value=1, max_value=12, value=1, step=1, key="sa_race")

    input_mode = st.radio("Input Source", ["📋 Paste Formgrids (Racecard or Formlines)", "📄 Upload Racecard PDF"], horizontal=True)
    extracted_text = ""
    if input_mode.startswith("📋"):
        extracted_text = st.text_area("Copy & paste directly from Formgrids:", height=180)
    else:
        uploaded_pdf = st.file_uploader("Upload SA Racecard PDF", type=["pdf"])
        if uploaded_pdf is not None and HAS_PDFPLUMBER:
            with pdfplumber.open(uploaded_pdf) as pdf:
                selected_page = st.selectbox("Select PDF Page", list(range(1, len(pdf.pages) + 1)), key="sa_pdf_page")
                extracted_text = pdf.pages[selected_page - 1].extract_text(layout=True) or ""


    if extracted_text.strip():
        sa_df, detected_mode = parse_sa_text(extracted_text)
        if sa_df.empty:
            st.warning("Could not detect runner rows. Check that you copied the runner rows cleanly.")
        else:
            st.caption(f"✅ Auto-detected format: **{detected_mode}** ({len(sa_df)} entries)")
            if detected_mode == "Formgrids Formlines":
                sa_df["Tag"] = sa_df.apply(lambda r: " ".join([x for x in ["🔥 Placed/Close" if r["Fin"] <= 3 else ("⚡ Tight LBH" if r["LBH"] <= 2.5 else ""), "🎯 Low Draw" if r["Draw"] <= 4 else ""] if x]), axis=1)
                st.dataframe(sa_df[["No", "Horse", "Form Source", "Fin", "LBH", "Draw", "Wgt", "Tag", "Ref Race"]], use_container_width=True, hide_index=True)
                if st.button("💾 Save These Horses to Formlines Matcher Bank", type="primary", use_container_width=True):
                    for _, r in sa_df.iterrows():
                        k = norm_horse_name(r["Horse"])
                        if k:
                            st.session_state.sa_formlines_bank[k] = {"source": r["Form Source"], "fin": r["Fin"], "lbh": r["LBH"], "ref": r["Ref Race"]}
                    st.success("Stored! Now paste a daily racecard to see automatic matches.")
                sa_opts = [f"{r['Horse']} (ex-{r['Form Source']}, Fin {r['Fin']}, {r['LBH']}L)" for _, r in sa_df.iterrows()]
                sa_key = f"{sa_track} Formlines"
            else:
                max_mr = sa_df["MR"].max()
                def tag_sa(r):
                    b = []
                    nn = norm_horse_name(r["Horse"])
                    if nn in st.session_state.sa_formlines_bank:
                        fl = st.session_state.sa_formlines_bank[nn]
                        b.append(f"🔥 Hot Form (Fin {fl['fin']}, {fl['lbh']}L)")
                    if max_mr > 0 and r["MR"] == max_mr:
                        b.append("⭐ Top MR")
                    if str(r["Draw"]).isdigit() and 1 <= int(r["Draw"]) <= 4:
                        b.append("🎯 Low Draw")
                    return " | ".join(b)
                sa_df["Tag"] = sa_df.apply(tag_sa, axis=1)
                cols = ["No", "Draw", "Horse", "MR (HFM)", "Wgt", "Days", "Equip", "Tag", "Jockey", "Trainer"] if detected_mode == "Formgrids Racecard" else ["No", "Draw", "Horse", "Wgt", "MR", "Odds", "Tag", "Jockey / Trainer / Notes"]
                st.dataframe(sa_df[cols], use_container_width=True, hide_index=True)
                sa_opts = [f"#{r['No']} {r['Horse']} (Dr {r['Draw']}, MR {r['MR (HFM)']})" for _, r in sa_df.iterrows()]
                sa_key = f"{sa_track} R{sa_race_no}"

            st.divider()
            sa_picked = st.multiselect("Select SA picks:", sa_opts, default=[], key=f"sa_pick_{sa_key}_{detected_mode}")



            sa_line = f"{sa_key} ({sa_date.strftime('%Y-%m-%d')}): " + (", ".join(sa_picked) if sa_picked else "None")
            sb1, sb2 = st.columns(2)
            with sb1:
                if st.button("➕ Save SA Picks", use_container_width=True, key="sa_save"):
                    st.session_state.sa_saved_picks[sa_key] = sa_line
                    st.success(f"Saved {sa_key}")
            with sb2:
                if st.button("🗑️ Clear SA Sheet", use_container_width=True, key="sa_clear"):
                    st.session_state.sa_saved_picks = {}
                    st.rerun()
            st.code("\n".join(st.session_state.sa_saved_picks.values()) if st.session_state.sa_saved_picks else sa_line, language="text")

if st.session_state.hk_saved_picks or st.session_state.sa_saved_picks:
    st.divider()
    st.subheader("🌍 Master Daily Sheet (HK + SA Combined)")
    master_lines = []
    if st.session_state.hk_saved_picks:
        master_lines.append("=== 🇭🇰 HONG KONG ===")
        master_lines.extend(st.session_state.hk_saved_picks.values())
    if st.session_state.sa_saved_picks:
        if master_lines:
            master_lines.append("")
        master_lines.append("=== 🇿🇦 SOUTH AFRICA ===")
        master_lines.extend(st.session_state.sa_saved_picks.values())
    master_text = "\n".join(master_lines)
    st.code(master_text, language="text")
    st.download_button("⬇️ Download Combined Daily Picks (.txt)", master_text, file_name=f"Daily_Picks_{date.today().strftime('%Y-%m-%d')}.txt", use_container_width=True)

