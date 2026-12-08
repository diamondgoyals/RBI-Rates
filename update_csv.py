import os
from io import StringIO
from datetime import datetime
from zoneinfo import ZoneInfo
import pandas as pd
from playwright.sync_api import sync_playwright

RBI_HOME_URL = "https://www.rbi.org.in/"
RBI_ARCHIVE_URL = "https://www.rbi.org.in/scripts/referenceratearchive.aspx"

# Always save the CSV inside the exact same folder as this script
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
CSV_FILENAME = os.path.join(SCRIPT_DIR, "rbi_forex_reference_rates_long.csv")
DEFAULT_START_DATE = "01/04/2020"

CURRENCY_UNITS = {
    "USD": 1,
    "GBP": 1,
    "EUR": 1,
    "AED": 1,
    "JPY": 100,
    "IDR": 10000,
    "RUB": 1,
}


def fetch_rbi_reference_rates(from_date: str, to_date: str) -> pd.DataFrame:
    print("Initializing RBI session...")
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled"],
        )
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            viewport={"width": 1920, "height": 1080},
        )
        page = context.new_page()

        # Step 1: Load homepage first to clear the welcome popup and establish session cookies
        page.goto(RBI_HOME_URL, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(3000)

        english_btn = page.locator(
            "input[value='English'], button:has-text('English'), a:has-text('English')"
        ).first
        if english_btn.is_visible():
            print("Selecting 'English' on welcome popup...")
            english_btn.click()
            page.wait_for_load_state("domcontentloaded")
            page.wait_for_timeout(3000)

        # Step 2: Navigate directly to the Reference Rate Archive page
        print(f"Navigating directly to {RBI_ARCHIVE_URL}...")
        page.goto(RBI_ARCHIVE_URL, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(3000)
        print(f"Current URL: {page.url}")

        # Ensure the 'All' checkbox is checked
        all_checkbox = page.locator("input[type='checkbox']:visible").first
        if all_checkbox.is_visible() and not all_checkbox.is_checked():
            all_checkbox.check()
            page.wait_for_timeout(500)

        # Find the visible From Date and To Date boxes
        visible_inputs = page.locator("input[type='text']:visible")
        count = visible_inputs.count()
        if count < 2:
            print("Page title:", page.title())
            browser.close()
            raise RuntimeError("Could not find the From/To date boxes on the archive page.")

        print(f"Entering dates: {from_date} to {to_date}...")
        from_box = visible_inputs.nth(count - 2)
        to_box = visible_inputs.nth(count - 1)

        from_box.evaluate(
            "(el, val) => { el.removeAttribute('readonly'); el.value = val; el.dispatchEvent(new Event('change')); }",
            from_date,
        )
        to_box.evaluate(
            "(el, val) => { el.removeAttribute('readonly'); el.value = val; el.dispatchEvent(new Event('change')); }",
            to_date,
        )

        # Click the 'GO' button
        go_btn = page.get_by_text("GO", exact=True).locator("visible=true").first
        go_btn.click()

        # Wait for the table if rates exist; safely continue if it's a holiday/weekend
        try:
            page.wait_for_selector("table td", timeout=20000)
            page.wait_for_timeout(2000)
        except Exception:
            pass

        html_content = page.content()
        browser.close()

    tables = pd.read_html(StringIO(html_content))
    records = []

    for tbl in tables:
        if isinstance(tbl.columns, pd.MultiIndex):
            col_names = [" ".join(str(c) for c in col).upper() for col in tbl.columns]
        else:
            col_names = [str(c).upper() for c in tbl.columns]

        if not any("USD" in c for c in col_names) and len(tbl) > 1:
            first_row_vals = [str(v).upper() for v in tbl.iloc[0].tolist()]
            if any("USD" in v for v in first_row_vals):
                col_names = first_row_vals
                tbl = tbl.iloc[1:].reset_index(drop=True)

        if not any("USD" in c for c in col_names):
            continue

        tbl.columns = col_names
        date_col = tbl.columns[0]

        for _, row in tbl.iterrows():
            raw_date = str(row[date_col]).strip()
            try:
                parsed_date = pd.to_datetime(raw_date, format="mixed", dayfirst=True).strftime("%Y-%m-%d")
            except Exception:
                continue

            for col_name in tbl.columns[1:]:
                currency = None
                for code in CURRENCY_UNITS:
                    if code in col_name or (code == "JPY" and "YEN" in col_name):
                        currency = code
                        break

                if currency:
                    val_str = str(row[col_name]).strip().replace(",", "")
                    try:
                        rate_val = float(val_str)
                        if pd.notna(rate_val):
                            records.append({
                                "date": parsed_date,
                                "currency": currency,
                                "rate": rate_val,
                                "unit": CURRENCY_UNITS[currency],
                            })
                    except ValueError:
                        continue

    df = pd.DataFrame(records)
    if not df.empty:
        df = (
            df.drop_duplicates(subset=["date", "currency"])
            .sort_values(by=["date", "currency"])
            .reset_index(drop=True)
        )
    return df


def normalize_date_series(series: pd.Series) -> pd.Series:
    s = series.astype(str).str.strip()
    iso_mask = s.str.match(r"^\d{4}-\d{2}-\d{2}$")
    out = pd.Series(pd.NA, index=series.index, dtype="object")
    out[iso_mask] = s[iso_mask]
    if (~iso_mask).any():
        parsed_other = pd.to_datetime(
            s[~iso_mask], format="mixed", dayfirst=True, errors="coerce"
        )
        out.loc[~iso_mask] = parsed_other.dt.strftime("%Y-%m-%d")
    return out


if __name__ == "__main__":
    ist_now = datetime.now(ZoneInfo("Asia/Kolkata"))
    today_dt = ist_now.date()
    today_iso = today_dt.strftime("%Y-%m-%d")
    today_str = today_dt.strftime("%d/%m/%Y")

    if os.path.exists(CSV_FILENAME):
        base_df = pd.read_csv(CSV_FILENAME)
        base_df["date"] = normalize_date_series(base_df["date"])
        base_df = base_df[base_df["date"].notna()].copy()

        valid_past_dates = sorted(d for d in base_df["date"].unique() if d <= today_iso)
        if valid_past_dates:
            max_existing_date = valid_past_dates[-1]
            start_dt = datetime.strptime(max_existing_date, "%Y-%m-%d").date()
            start_date = start_dt.strftime("%d/%m/%Y")
        else:
            max_existing_date = None
            start_date = DEFAULT_START_DATE
    else:
        base_df = pd.DataFrame(columns=["date", "currency", "rate", "unit"])
        max_existing_date = None
        start_date = DEFAULT_START_DATE

    print(f"Existing max date in CSV: {max_existing_date}")
    df_new = fetch_rbi_reference_rates(from_date=start_date, to_date=today_str)

    if df_new.empty:
        print("No rates returned from RBI archive.")
    else:
        if max_existing_date:
            truly_new = df_new[df_new["date"] > max_existing_date].copy()
        else:
            truly_new = df_new.copy()

        if truly_new.empty:
            print(f"No new dates after {max_existing_date}. CSV already up to date.")
        else:
            print(
                f"\nFetched {len(truly_new)} new rows "
                f"(from {truly_new['date'].min()} to {truly_new['date'].max()})."
            )
            print(truly_new.to_string(index=False))

            combined_df = (
                pd.concat([base_df, truly_new])
                .drop_duplicates(subset=["date", "currency"], keep="last")
                .sort_values(by=["date", "currency"])
                .reset_index(drop=True)
            )
            combined_df.to_csv(CSV_FILENAME, index=False)
            print(f"\nDone! Updated '{CSV_FILENAME}' ({len(combined_df)} total rows).")
