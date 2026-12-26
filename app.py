import hmac
from datetime import datetime, time
from zoneinfo import ZoneInfo

import pandas as pd
import requests
import streamlit as st

IST = ZoneInfo("Asia/Kolkata")

st.set_page_config(page_title="RFID Attendance", page_icon="🪪", layout="wide")


# ---------------------------------------------------------------- login
if not st.session_state.get("logged_in"):
    st.title("RFID Attendance")
    with st.form("login"):
        password = st.text_input("Password", type="password")
        if st.form_submit_button("Log in"):
            if hmac.compare_digest(password.encode(), st.secrets["APP_PASSWORD"].encode()):
                st.session_state["logged_in"] = True
                st.rerun()
            st.error("Wrong password")
    st.stop()


# ------------------------------------------------------ cloud connection
def call_api(action, **data):
    """Send one request to the Google Apps Script web app."""
    try:
        response = requests.post(
            st.secrets["API_URL"],
            json={"key": st.secrets["ADMIN_KEY"], "action": action, **data},
            timeout=30,
        )
        response.raise_for_status()
        result = response.json()
    except requests.exceptions.JSONDecodeError:
        return {"ok": False, "error": "Google did not return data. Check that the web app "
                                      "is deployed with access set to 'Anyone'."}
    except requests.RequestException as err:
        return {"ok": False, "error": f"Could not reach Google ({type(err).__name__})."}
    return result


@st.cache_data(ttl=15, show_spinner="Loading...")
def load_data():
    result = call_api("load")
    if not result["ok"]:
        raise RuntimeError(result["error"])  # errors are not cached
    return result


def save(message, action, **data):
    result = call_api(action, **data)
    if result["ok"]:
        load_data.clear()
        st.session_state["message"] = message
        st.rerun()
    st.error(result["error"])


try:
    data = load_data()
except RuntimeError as err:
    st.error(str(err))
    st.button("Try again")
    st.stop()

users = pd.DataFrame(data["users"], columns=["UID", "Name", "Added On"])
attendance = pd.DataFrame(data["attendance"], columns=data["attendance_columns"])
break_numbers = [
    c.split()[1] for c in attendance.columns if c.startswith("Break ") and c.endswith(" Out")
]
for column in attendance.columns:
    if column.endswith("(min)") or column in ("Breaks", "Hours Worked"):
        attendance[column] = pd.to_numeric(attendance[column], errors="coerce")


def saved_breaks(row):
    """All breaks in one row as (out, in) text pairs; 'in' is empty while still out."""
    pairs = [(row[f"Break {n} Out"], row[f"Break {n} In"]) for n in break_numbers]
    return [pair for pair in pairs if pair[0]]


new_cards = pd.DataFrame(data["new_cards"], columns=["UID", "Last Tapped"])
names = dict(zip(users["UID"], users["Name"]))


# ----------------------------------------------------------------- page
left, right = st.columns([5, 1], vertical_alignment="bottom")
left.title("RFID Attendance")
if right.button("Refresh"):
    load_data.clear()
    st.rerun()

if "message" in st.session_state:
    st.toast(st.session_state.pop("message"), icon="✅")

tab_log, tab_breaks, tab_cards, tab_manual = st.tabs(
    ["Attendance", "Breaks", "Cards", "Manual entry"]
)

today = datetime.now(IST).date()
view = attendance.iloc[:0]

with tab_log:
    c1, c2 = st.columns(2)
    period = c1.date_input("Dates", value=(today, today), format="DD/MM/YYYY")
    people = c2.multiselect("People (empty = everyone)", sorted(attendance["Name"].unique()))

    if len(period) < 2:
        st.info("Pick an end date too.")
    else:
        view = attendance[
            attendance["Date"].between(period[0].isoformat(), period[1].isoformat())
        ]
        if people:
            view = view[view["Name"].isin(people)]

        view = view.sort_values(["Date", "Login"], ascending=False)
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("People present", view["UID"].nunique())
        m2.metric("Late logins", int((view["Late (min)"] > 0).sum()))
        m3.metric("Took extra break", int((view["Extra Break (min)"] > 0).sum()))
        m4.metric("Not logged out", int((view["Logout"] == "").sum()))

        if view.empty:
            st.info("No attendance for this selection.")
        else:
            st.dataframe(view, hide_index=True)
            st.download_button(
                "Download CSV", view.to_csv(index=False), "attendance.csv", "text/csv"
            )

with tab_breaks:
    st.subheader("Out right now")
    now = datetime.now(IST)
    out_now = []
    for _, row in attendance[attendance["Date"] == today.isoformat()].iterrows():
        breaks = saved_breaks(row)
        if breaks and not breaks[-1][1] and not row["Logout"]:
            left_at = datetime.combine(today, time.fromisoformat(breaks[-1][0]), IST)
            minutes = max(0, int((now - left_at).total_seconds() // 60))
            out_now.append({
                "Name": row["Name"], "Out since": breaks[-1][0], "Minutes so far": minutes,
                "Total break today (min)": int(row["Total Break (min)"]) + minutes,
            })
    if out_now:
        st.dataframe(pd.DataFrame(out_now), hide_index=True)
    else:
        st.info("Nobody is on a break.")

    st.subheader("Break time per person")
    st.caption("For the dates and people chosen in the Attendance tab.")
    if view.empty:
        st.info("No attendance for this selection.")
    else:
        summary = view.groupby(["UID", "Name"], as_index=False).agg(**{
            "Days": ("Date", "nunique"),
            "Breaks": ("Breaks", "sum"),
            "Total break (min)": ("Total Break (min)", "sum"),
            "Extra break (min)": ("Extra Break (min)", "sum"),
        })
        summary["Average per day (min)"] = (
            summary["Total break (min)"] / summary["Days"]
        ).round(1)
        st.dataframe(
            summary.drop(columns="UID").sort_values("Total break (min)", ascending=False),
            hide_index=True,
        )

with tab_cards:
    st.subheader("Register a card")
    st.caption("Tap a new card on the reader, press Refresh, then give it a name here.")
    if not new_cards.empty:
        st.write("New cards waiting for a name:")
        st.dataframe(new_cards.iloc[::-1], hide_index=True)
    waiting = new_cards["UID"].iloc[::-1].tolist()
    with st.form("register", clear_on_submit=True):
        uid = st.selectbox(
            "Card UID", waiting, index=0 if waiting else None,
            accept_new_options=True, placeholder="Choose or type a UID",
        )
        name = st.text_input("Name")
        if st.form_submit_button("Save card"):
            if uid and name.strip():
                save(f"Saved {name.strip()}.", "save_user", uid=uid, name=name)
            else:
                st.error("Enter both the UID and the name.")

    st.subheader("Registered cards")
    if users.empty:
        st.info("No cards registered yet.")
    else:
        st.dataframe(users, hide_index=True)
        with st.expander("Remove a card"):
            st.caption("Past attendance is kept.")
            gone = st.selectbox(
                "Card to remove", users["UID"], index=None,
                format_func=lambda u: f"{names[u]} ({u})",
            )
            if st.button("Remove card", disabled=gone is None):
                save(f"Removed {names[gone]}.", "delete_user", uid=gone)

with tab_manual:
    st.caption("Add a day for someone who forgot their card, or correct a day already saved.")
    if users.empty:
        st.info("Register a card first.")
    else:
        c1, c2 = st.columns(2)
        who = c1.selectbox(
            "Person", users["UID"], format_func=lambda u: f"{names[u]} ({u})"
        )
        day = c2.date_input("Date", value=datetime.now(IST).date(), format="DD/MM/YYYY")
        saved = attendance[(attendance["UID"] == who) & (attendance["Date"] == day.isoformat())]
        if not saved.empty:
            st.info("This day is already saved. Saving again replaces it.")

        row = saved.iloc[-1] if not saved.empty else None
        version = "-".join(map(str, row)) if row is not None else "new"
        key = f"{who}-{day}-{version}"

        def time_box(place, label, column, default=None):
            old = row[column] if row is not None else ""
            box = f"{column}-{key}"
            # Set through session state so that a saved time can also be cleared
            if box not in st.session_state:
                st.session_state[box] = time.fromisoformat(old) if old else default
            return place.time_input(label, value=None, step=60, key=box)

        old_breaks = pd.DataFrame(
            [[time.fromisoformat(t) if t else None for t in pair]
             for pair in (saved_breaks(row) if row is not None else [])],
            columns=["Out", "In"], dtype="object",
        )
        with st.form("manual"):
            f1, f2 = st.columns(2)
            login = time_box(f1, "Login", "Login", time(9, 30))
            logout = time_box(f2, "Logout (optional)", "Logout")
            st.write("Breaks (one line for each break)")
            table = st.data_editor(
                old_breaks, num_rows="dynamic", hide_index=True, key=f"breaks-{key}",
                column_config={
                    c: st.column_config.TimeColumn(c, format="HH:mm", step=60)
                    for c in ("Out", "In")
                },
            )
            if st.form_submit_button("Save entry"):
                breaks = [
                    tuple(None if pd.isna(t) else t for t in pair)
                    for pair in table[["Out", "In"]].itertuples(index=False)
                ]
                breaks = [pair for pair in breaks if any(pair)]
                order = [t for t in [login, *sum(breaks, ()), logout] if t]
                unfinished = [pair for pair in breaks if not pair[1]]
                if login is None:
                    st.error("Login time is needed.")
                elif any(not pair[0] for pair in breaks):
                    st.error("Every break needs an Out time.")
                elif unfinished and (logout or unfinished != breaks[-1:]):
                    st.error("A break has no In time.")
                elif order != sorted(order):
                    st.error("Times must be in order: login, breaks, logout.")
                else:
                    text = lambda t: t.strftime("%H:%M:%S") if t else ""
                    save(
                        f"Saved entry for {names[who]}.", "add_entry", uid=who,
                        date=day.isoformat(), login=text(login), logout=text(logout),
                        breaks=[{"out": text(o), "in": text(i)} for o, i in breaks],
                    )
