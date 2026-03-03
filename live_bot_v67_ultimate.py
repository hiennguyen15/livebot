import pandas as pd
import numpy as np
import os
import glob
from datetime import datetime, time, timedelta
import warnings
import time as time_lib
from vnstock3.botbuilder.noti import Messenger

# Suppress warnings
warnings.filterwarnings('ignore')

# ---------------------------------------------------------
# 1. TELEGRAM CONFIGURATION
# ---------------------------------------------------------
TELEGRAM_CONFIG = {
    'channel': '-1002331569516',
    'token': '8072054148:AAFqbEilAEO4PAXSPbaaek1wbLhoZSPD6SY'
}


class LiveBotV67_Ultimate:
    def __init__(self, cache_path, daily_path, icb_path):
        self.cache_path = cache_path
        self.daily_path = daily_path
        self.icb_path = icb_path
        self.icb_df = self.load_icb_mapping()

        self.report_dir = os.path.join(
            os.path.dirname(self.cache_path), "reports")
        os.makedirs(self.report_dir, exist_ok=True)

        self.telemetry_dir = '/Users/hiennguyen/Library/CloudStorage/GoogleDrive-hien.ngvinh@gmail.com/My Drive/telemetry'
        os.makedirs(self.telemetry_dir, exist_ok=True)

        try:
            self.messenger = Messenger(
                platform='telegram', channel=TELEGRAM_CONFIG['channel'], token_key=TELEGRAM_CONFIG['token'])
            print("[-] Telegram Messenger initialized successfully.")
        except Exception as e:
            print(f"[!] Warning: Telegram initialization failed. {e}")
            self.messenger = None

        # --- STATE TRACKING ---
        self.alert_memory = {}
        self.today_signals = []
        self.last_telemetry_state = {}
        self.sector_hod_breadth = {}

        # Volatility Cool-Down Tracker
        self.volatility_cooldown = {}

        self.last_scan_date = datetime.now().date()
        self.eod_report_sent = False

        self.TOTAL_COST = 0.0025

        # --- THE OPTIMIZED PARAMETERS (STRICT & SAFE) ---
        self.VOLATILE_SECTORS = [
            'BẤT ĐỘNG SẢN', 'DỊCH VỤ TÀI CHÍNH', 'TÀI NGUYÊN CƠ BẢN', 'DẦU KHÍ']
        self.STABLE_SECTORS = ['NGÂN HÀNG', 'ĐIỆN, NƯỚC & XĂNG DẦU KHÍ ĐỐT', 'BẢO HIỂM',
                               'THỰC PHẨM VÀ ĐỒ UỐNG', 'Y TẾ',
                               'CÔNG NGHỆ THÔNG TIN', 'TRUYỀN THÔNG', 'Ô TÔ VÀ PHỤ TÙNG']
        self.DANGER_ZONE_EXCEPTIONS = ['DẦU KHÍ']

        self.RVOL_THRESHOLD = 1.3
        self.LONE_WOLF_RVOL_THRESHOLD = 2.0  # Superman Standard for Lone Wolves

        self.TRAILING_BUY_OFFSET = 0.010

        # STRICT SETTINGS TO AVOID TRAPS
        self.MIN_SECTOR_BREADTH = 0.50
        self.INITIAL_DECAY_LIMIT = 0.08  # Strict Decay Limit (0.08)

        self.START_STRENGTH = 0.00
        self.END_STRENGTH = 0.65

        self.MAX_SIGMA = 8.0
        self.MIN_UP_POINTS = 10
        self.COOL_DOWN_MINUTES = 15  # Stability Requirement

        self.CORR_FILE = '/Users/hiennguyen/Desktop/2023_stocks/ticker_sector_correlations.csv'
        self.MIN_CORRELATION = 0.50
        self.corr_map = self.load_correlations()

        # KEPT SAFE TIME WALL
        self.CHAOS_END = time(10, 0)

        self.LUNCH_START = time(11, 30)
        self.LUNCH_END = time(13, 0)
        self.MARKET_CLOSE = time(14, 30)

        self.MORNING_CUTOFF = time(10, 45)
        self.AFTERNOON_RESUME = time(13, 15)

    def load_icb_mapping(self):
        if not os.path.exists(self.icb_path):
            return None
        try:
            df = pd.read_csv(self.icb_path)
            df.columns = [c.lower() for c in df.columns]
            if 'symbol' in df.columns:
                df['symbol'] = df['symbol'].astype(
                    str).str.strip().str.upper()
            target_col = 'icb_name2' if 'icb_name2' in df.columns else df.columns[-1]
            df = df.rename(columns={target_col: 'sector'})
            df['sector'] = df['sector'].str.upper().str.strip()
            # --- FIX TELEGRAM BUG: Đổi ký tự & thành chữ VÀ ---
            df['sector'] = df['sector'].str.replace('&', 'VÀ')
            return df[['symbol', 'sector']]
        except:
            return None

    def load_correlations(self):
        if not os.path.exists(self.CORR_FILE):
            return {}
        try:
            df = pd.read_csv(self.CORR_FILE)
            return pd.Series(df['correlation'].values, index=df['ticker']).to_dict()
        except:
            return {}

    def calculate_valid_minutes(self, start_time, end_time):
        def to_mins(t): return t.hour * 60 + t.minute
        t_s = to_mins(start_time)
        t_e = to_mins(end_time)
        t_lunch_s = to_mins(self.LUNCH_START)
        t_lunch_e = to_mins(self.LUNCH_END)
        if t_s >= t_e:
            return 0
        morning_mins = max(0, min(t_e, t_lunch_s) - t_s)
        afternoon_mins = max(0, t_e - max(t_s, t_lunch_e))
        return morning_mins + afternoon_mins

    def get_dynamic_threshold(self, breakout_time, current_time):
        total_valid_duration = self.calculate_valid_minutes(
            breakout_time, self.MARKET_CLOSE)
        if total_valid_duration == 0:
            return self.END_STRENGTH
        elapsed_valid = self.calculate_valid_minutes(
            breakout_time, current_time.time())
        ratio = max(0, min(1.0, elapsed_valid / total_valid_duration))
        return self.START_STRENGTH + ratio * (self.END_STRENGTH - self.START_STRENGTH)

    def find_optimal_threshold(self, velocities, current_vol):
        if current_vol == 0 or np.isnan(current_vol) or len(velocities) == 0:
            return None, 0
        neg_velocities = velocities[velocities < 0]
        if len(neg_velocities) == 0:
            return 0.5, np.sum(velocities > (0.5 * current_vol))
        required_sigma = np.abs(np.min(neg_velocities)) / current_vol
        final_sigma = max(required_sigma * 1.01, 0.5)
        limit = final_sigma * current_vol
        up_points = np.sum(velocities > limit)
        return final_sigma, up_points

    def get_latest_data(self):
        daily_files = sorted(glob.glob(os.path.join(
            self.daily_path, "ohlc_*.parquet")))
        if not daily_files:
            return None, None

        daily_dfs = []
        for f in daily_files[-20:]:
            try:
                temp = pd.read_parquet(f)
                temp.columns = [c.lower() for c in temp.columns]
                if 'date' not in temp.columns:
                    base = os.path.basename(f)
                    date_str = base.replace(
                        'ohlc_', '').replace('.parquet', '')
                    temp['date'] = pd.to_datetime(date_str)
                else:
                    temp['date'] = pd.to_datetime(temp['date'])

                # FIX 1: Normalize daily data dates
                if temp['date'].dt.tz is not None:
                    temp['date'] = temp['date'].dt.tz_localize(None)

                temp['ticker'] = temp['ticker'].astype(
                    str).str.strip().str.upper()
                daily_dfs.append(temp)
            except:
                continue

        if not daily_dfs:
            return None, None
        daily_master = pd.concat(daily_dfs, ignore_index=True)
        daily_master = daily_master.sort_values(['ticker', 'date'])

        intra_files = glob.glob(os.path.join(self.cache_path, "*.parquet"))
        if not intra_files:
            return daily_master, None

        snapshot_list = []
        for f in intra_files:
            try:
                if os.path.getsize(f) < 100:
                    continue
                ticker = os.path.basename(f).replace('.parquet', '').upper()
                df = pd.read_parquet(f)
                if df.empty or len(df) < 2:
                    continue

                df.columns = [c.lower() for c in df.columns]
                if 'price' in df.columns:
                    df = df.rename(columns={'price': 'close'})
                if 'close' not in df.columns or 'volume' not in df.columns:
                    continue

                if 'time' in df.columns:
                    df['time'] = pd.to_datetime(df['time'])

                    # --- CRITICAL FIX: REMOVE TIMEZONE ---
                    if df['time'].dt.tz is not None:
                        df['time'] = df['time'].dt.tz_localize(None)

                    df = df.sort_values('time')

                # VWAP
                df['pv'] = df['close'] * df['volume']
                df['cum_vol'] = df['volume'].cumsum()
                df['cum_pv'] = df['pv'].cumsum()
                df['vwap'] = df['cum_pv'] / df['cum_vol']
                vwap_val = df['vwap'].iloc[-1] if df['cum_vol'].iloc[-1] > 0 else df['close'].iloc[-1]

                # Burst Score
                avg_vol = df['volume'].mean()
                last_5 = df['volume'].tail(5).mean()
                burst = last_5 / avg_vol if avg_vol > 0 else 0

                # --- GOLDILOCKS STRENGTH LOGIC (No Decay) ---
                times = df['time'].dt.time
                valid_mask = (times >= self.CHAOS_END) & (
                    (times < self.LUNCH_START) | (times >= self.LUNCH_END))

                # Standard volume calculation (Equal weighting)
                df['valid_vol'] = np.where(valid_mask, df['volume'], 0)
                df['valid_vol_above'] = np.where(valid_mask & (
                    df['close'] > df['vwap']), df['volume'], 0)

                cum_valid_vol = df['valid_vol'].sum()
                cum_valid_vol_above = df['valid_vol_above'].sum()
                vol_strength_pct = cum_valid_vol_above / \
                    cum_valid_vol if cum_valid_vol > 0 else 0.0

                breakout_mask = (df['close'] > df['vwap']) & valid_mask
                first_breakout_time = df.loc[breakout_mask,
                                             'time'].iloc[0].time() if breakout_mask.any() else None

                session_open = df.iloc[0]['open'] if 'open' in df.columns else df.iloc[0]['close']
                current_time = df['time'].iloc[-1]

                # VELOCITY & BURST ENGINE
                df['time_diff'] = df['time'].diff().dt.total_seconds()
                df['vwap_diff'] = df['vwap'].diff()
                df['velocity'] = np.where(
                    df['time_diff'] > 0, df['vwap_diff'] / df['time_diff'], 0)
                df['smoothed_velocity'] = df['velocity'].rolling(
                    30, min_periods=1).mean()
                df['velocity_std'] = df['smoothed_velocity'].rolling(
                    60, min_periods=30).std()

                window_mask = (
                    df['time'] > (current_time - pd.Timedelta(minutes=30)))
                window_data = df[window_mask]

                best_sigma, burst_points = None, 0
                if not window_data.empty:
                    current_vol_std = df['velocity_std'].iloc[-1]
                    best_sigma, burst_points = self.find_optimal_threshold(
                        window_data['smoothed_velocity'].values, current_vol_std)

                snapshot_list.append({
                    'ticker': ticker,
                    'current_price': df['close'].iloc[-1],
                    'session_open': session_open,
                    'vwap': vwap_val,
                    'burst_score': burst,
                    'vol_strength_pct': vol_strength_pct,
                    'first_breakout_time': first_breakout_time,
                    'time': current_time,
                    'best_sigma': best_sigma,
                    'burst_points': burst_points
                })
            except:
                continue

        return daily_master, pd.DataFrame(snapshot_list)

    def scan_market(self):
        current_date = datetime.now().date()
        # current_date = datetime(2026, 2, 27).date()
        if current_date > self.last_scan_date:
            self.alert_memory.clear()
            self.today_signals.clear()
            self.last_telemetry_state.clear()
            self.sector_hod_breadth.clear()
            self.volatility_cooldown = {}  # Reset daily
            self.eod_report_sent = False
            self.last_scan_date = current_date
            self.corr_map = self.load_correlations()

        daily_df, intra_df = self.get_latest_data()
        if daily_df is None or intra_df is None or intra_df.empty:
            return

        if self.icb_df is not None:
            intra_df = intra_df.merge(
                self.icb_df, left_on='ticker', right_on='symbol', how='left')
            intra_df['sector'] = intra_df['sector'].fillna('UNKNOWN')
        else:
            intra_df['sector'] = 'UNKNOWN'

        intra_df['above_vwap'] = (
            intra_df['current_price'] > intra_df['vwap']).astype(int)
        sector_group = intra_df.groupby('sector')['above_vwap']
        intra_df['sector_breadth'] = intra_df['sector'].map(
            sector_group.mean().to_dict())
        intra_df['sector_count'] = intra_df['sector'].map(
            sector_group.count().to_dict())

        # UPDATE SECTOR HOD BREADTH FOR DECAY
        for sector, current_breadth in sector_group.mean().to_dict().items():
            self.sector_hod_breadth[sector] = max(
                self.sector_hod_breadth.get(sector, 0), current_breadth)

        telemetry_records = []
        signal_results = []

        # --- FIX 2: ENSURE CURRENT TIME IS NAIVE ---
        if 'time' in intra_df.columns:
            current_time_dt = intra_df['time'].max()
        else:
            current_time_dt = datetime.now()

        # Strip timezone if present
        if current_time_dt.tzinfo is not None:
            current_time_dt = current_time_dt.replace(tzinfo=None)

        current_scan_time = current_time_dt.time()
        # ---------------------------------------------------------
        # NEW: SECTOR ROTATION TRACKER (Saves every 5 mins)
        # ---------------------------------------------------------
        if current_time_dt.minute % 5 == 0 and current_time_dt.second < 15:
            health_file = os.path.join(
                self.telemetry_dir, f"Sector_Health_{current_date.strftime('%Y%m%d')}.csv")
            health_data = {'Time': current_time_dt.strftime('%H:%M:%S')}
            for sct, breadth_val in sector_group.mean().to_dict().items():
                health_data[sct] = round(breadth_val, 2)

            health_df = pd.DataFrame([health_data])
            if not os.path.exists(health_file):
                health_df.to_csv(health_file, index=False)
            else:
                health_df.to_csv(health_file, mode='a',
                                 header=False, index=False)

        for idx, row in intra_df.iterrows():
            ticker = row['ticker']
            sector = row['sector']
            price = row['current_price']
            vwap = row['vwap']
            open_price = row['session_open']

            req_strength = 0.0
            is_valid_strength = False
            if row['first_breakout_time'] is not None:
                req_strength = self.get_dynamic_threshold(
                    row['first_breakout_time'], current_time_dt)
                if row['vol_strength_pct'] >= req_strength:
                    is_valid_strength = True

            stock_corr = self.corr_map.get(ticker, 1.0)
            is_lone_wolf = (row['sector_count'] < 5) or (
                stock_corr < self.MIN_CORRELATION)
            is_valid_breadth = True if is_lone_wolf else (
                row['sector_breadth'] >= self.MIN_SECTOR_BREADTH)

            # --- NEW: VOLATILITY COOL-DOWN LOGIC ---
            best_sigma = row.get('best_sigma', 999.0)

            # --- FIX: EXPLICIT NAN FILTER ---
            if pd.isna(best_sigma):
                best_sigma = 999.0

            burst_points = row.get('burst_points', 0)
            if pd.isna(burst_points):
                burst_points = 0

            # If sigma is crazy high, mark the timestamp
            if best_sigma is not None and best_sigma > self.MAX_SIGMA:
                self.volatility_cooldown[ticker] = current_time_dt

            # FIX 3: USE A SAFE DEFAULT DATETIME (Avoiding OverflowError)
            safe_default_time = datetime(2000, 1, 1)
            last_unstable_time = self.volatility_cooldown.get(
                ticker, safe_default_time)

            # Ensure last_unstable_time is naive
            if isinstance(last_unstable_time, datetime) and last_unstable_time.tzinfo is not None:
                last_unstable_time = last_unstable_time.replace(tzinfo=None)

            time_since_instability = (
                current_time_dt - last_unstable_time).total_seconds()

            is_stable = False
            if best_sigma is not None and best_sigma <= self.MAX_SIGMA and time_since_instability >= (self.COOL_DOWN_MINUTES * 60):
                is_stable = True

            # Check Burst Points
            if burst_points < self.MIN_UP_POINTS:
                is_stable = False

            decay = self.sector_hod_breadth.get(
                sector, row['sector_breadth']) - row['sector_breadth']
            is_valid_decay = True
            if not is_lone_wolf and decay > self.INITIAL_DECAY_LIMIT:
                is_valid_decay = False

            setup_found = False
            regime = "NONE"
            status = "NO SETUP"
            ceiling_price = float('inf')

            is_eligible_time = True
            if self.MORNING_CUTOFF <= current_scan_time < self.AFTERNOON_RESUME:
                if sector not in self.DANGER_ZONE_EXCEPTIONS:
                    is_eligible_time = False

            if is_eligible_time and sector not in self.STABLE_SECTORS:
                is_volatile = sector in self.VOLATILE_SECTORS
                is_securities = (sector == 'DỊCH VỤ TÀI CHÍNH')

                history = daily_df[daily_df['ticker'] ==
                                   ticker].sort_values('date')
                history = history[history['date'].dt.date < current_date]

                if len(history) >= 15:
                    last_close = history['close'].iloc[-1]

                    # DYNAMIC CEILING DETECTION
                    historical_max_ret = (
                        history['high'] / history['close'].shift(1) - 1).max()

                    if pd.isna(historical_max_ret) or historical_max_ret <= 0.072:
                        margin = 0.07  # HOSE
                    elif historical_max_ret <= 0.102:
                        margin = 0.10  # HNX
                    else:
                        margin = 0.15  # UPCOM

                    ceiling_price = last_close * (1 + margin)

                    def get_ret(d): return last_close / \
                        history['close'].iloc[-(d+1)] - 1

                    def get_vol(d):
                        h = history['high'].iloc[-d:].max()
                        l = history['low'].iloc[-d:].min()
                        # return (h - l) / history['close'].iloc[-(d+1)]
                        return (h - l) / last_close  # Matches the backtester!

                    if is_volatile:
                        # SUPER CORE A: 10-day trend > 4%, 7-9 day base (8-9 for Securities), < 4% ret, < 14% vol
                        if get_ret(10) > 0.04:
                            base_range = [8, 9] if is_securities else [7, 8, 9]
                            for d in base_range:
                                if abs(get_ret(d)) <= 0.04 and get_vol(d) < 0.14:
                                    setup_found = True
                                    regime = "CORE A (Super Momentum)"
                                    break
                    else:
                        # SUPER CORE B: 6-day trend > 3%, 9-12 day base, < 4% ret, < 14% vol
                        if get_ret(6) > 0.03:
                            for d in [9, 10, 11, 12]:
                                if abs(get_ret(d)) <= 0.04 and get_vol(d) < 0.14:
                                    setup_found = True
                                    regime = "CORE B (Super Base)"
                                    break

            if setup_found:
                safe_entry_price = price * (1 + self.TRAILING_BUY_OFFSET)

                if price > vwap and price >= open_price:
                    # --- NEW: SUPERMAN STANDARD FOR LONE WOLVES ---
                    req_rvol = self.LONE_WOLF_RVOL_THRESHOLD if is_lone_wolf else self.RVOL_THRESHOLD

                    if row['burst_score'] > req_rvol:
                        if safe_entry_price >= ceiling_price:
                            status = "NEAR CEILING (NO ROOM)"
                        elif not is_valid_strength or not is_valid_breadth:
                            status = "WAIT BREADTH/STRENGTH"
                        elif not is_valid_decay:
                            status = "DECAYING BREADTH"
                        elif not is_stable:
                            if time_since_instability < (self.COOL_DOWN_MINUTES * 60):
                                status = "WAIT STABILITY"
                            else:
                                status = "WAIT VELOCITY"
                        else:
                            status = "** BUY SIGNAL **"
                    else:
                        status = "WAIT VOLUME"
                else:
                    status = "BELOW VWAP/OPEN"
            # ---------------------------------------------------------
            # NEW: NEAR MISS TRACKER
            # ---------------------------------------------------------
            # If rejected, but volume is huge (Burst > 2.0) and price > VWAP, flag it!
            if status != "** BUY SIGNAL **" and row.get('burst_score', 0) >= 2.0 and price > vwap:
                status = f"NEAR MISS: {status}"

            sigma_display = round(
                best_sigma, 2) if best_sigma is not None else 0.0

            current_state = {
                'Ticker': ticker, 'Sector': sector, 'Regime': regime, 'Price': round(price, 2), 'VWAP': round(vwap, 2),
                'RVol': round(row['burst_score'], 2), 'Strength': round(row['vol_strength_pct'], 2),
                'Req_Str': round(req_strength, 2), 'Breadth': round(row['sector_breadth'], 2),
                'Sigma': sigma_display, 'Burst': int(burst_points), 'Decay': round(decay, 2),
                'Is_Lone_Wolf': is_lone_wolf, 'Status': status
            }

            if current_state != self.last_telemetry_state.get(ticker):
                self.last_telemetry_state[ticker] = current_state

                log_record = current_state.copy()
                log_record['Scan_Time'] = current_time_dt.strftime('%H:%M:%S')
                telemetry_records.append(log_record)

            if setup_found:
                safe_entry_price = price * (1 + self.TRAILING_BUY_OFFSET)
                signal_results.append({
                    'Scan_Time': current_time_dt.strftime('%H:%M:%S'), 'Ticker': ticker,
                    'Sector': sector, 'Regime': regime, 'Price': round(price, 2), 'VWAP': round(vwap, 2),
                    'RVol': round(row['burst_score'], 2), 'Strength': round(row['vol_strength_pct'], 2),
                    'Req_Str': round(req_strength, 2), 'Breadth': round(row['sector_breadth'], 2),
                    'Sigma': sigma_display, 'Burst': int(burst_points), 'Decay': round(decay, 2),
                    'Is_Lone_Wolf': is_lone_wolf, 'Status': status, 'Target_Entry': round(safe_entry_price, 2),
                    'Ceiling': round(ceiling_price, 2)
                })

        if telemetry_records:
            telemetry_df = pd.DataFrame(telemetry_records)
            telemetry_file = os.path.join(
                self.telemetry_dir, f"Daily_Telemetry_{current_date.strftime('%Y%m%d')}.parquet")
            try:
                if os.path.exists(telemetry_file):
                    existing_df = pd.read_parquet(telemetry_file)
                    combined_df = pd.concat(
                        [existing_df, telemetry_df], ignore_index=True)
                    combined_df.to_parquet(telemetry_file, index=False)
                else:
                    telemetry_df.to_parquet(telemetry_file, index=False)
            except Exception as e:
                print(f"[*] Telemetry save error: {e}")

        # --- TELEGRAM ALERTS (CLEAN - NO MONITOR HOOK) ---
        for res in signal_results:
            if res['Status'] == "** BUY SIGNAL **":
                ticker = res['Ticker']
                signal_time_str = res['Scan_Time']
                current_price = res['Price']

                send_alert = False
                is_update = False
                pct_str = ""
                alert_count = 1

                if ticker not in self.alert_memory:
                    send_alert = True
                    initial_price = current_price
                else:
                    last_alert = self.alert_memory[ticker]
                    initial_price = last_alert['Initial_Price']
                    alert_count = last_alert.get('Alert_Count', 1) + 1

                    time_since_last = (current_time_dt -
                                       last_alert['time']).total_seconds()
                    price_change_pct = abs(
                        current_price - last_alert['Price']) / last_alert['Price']
                    rvol_jump = res['RVol'] - last_alert['RVol']

                    if price_change_pct >= 0.005 or rvol_jump >= 0.3:
                        send_alert = True
                        is_update = True
                    elif time_since_last >= 300:
                        send_alert = True
                        is_update = True

                if send_alert:
                    if is_update or ticker in self.alert_memory:
                        total_pct_change = (
                            current_price - initial_price) / initial_price
                        pct_str = f" ({total_pct_change:+.2%})"

                    # FIXED HEADER
                    if is_update:
                        header = "🔔 UPDATE (Alert " + \
                            str(alert_count) + "): " + res['Ticker']
                    else:
                        header = "🟢 BUY (Alert 1): " + res['Ticker']

                    sector_display = f"{res['Sector']} [Lone Wolf]" if res[
                        'Is_Lone_Wolf'] else f"{res['Sector']} (Brdth: {res['Breadth']:.0%})"

                    # EXPLICIT STRING ADDITION
                    msg = header + "\n"
                    msg += "⏰ Time: " + signal_time_str + "\n"
                    msg += "Sector: " + sector_display + "\n"
                    msg += "Regime: " + res['Regime'] + "\n"
                    msg += "Price: " + \
                        str(current_price) + pct_str + \
                        " (Ceil: " + str(res['Ceiling']) + ")\n"
                    msg += "VWAP: " + \
                        str(res['VWAP']) + " | RVol: " + \
                        str(res['RVol']) + "x\n"
                    msg += "Str: " + \
                        str(int(res['Strength']*100)) + "% (Req: " + \
                        str(int(res['Req_Str']*100)) + "%)\n"
                    msg += "Burst/Sigma: " + \
                        str(res['Burst']) + " pts / " + \
                        str(res['Sigma']) + "\n"
                    msg += "🎯 Target Entry: " + str(res['Target_Entry'])

                    new_memory_state = {
                        'time': current_time_dt,
                        'Price': current_price,
                        'Initial_Price': initial_price,
                        'RVol': res['RVol'],
                        'Alert_Count': alert_count
                    }

                    if self.messenger:
                        try:
                            self.messenger.send_message(msg)
                            self.alert_memory[ticker] = new_memory_state

                            # CLEANED: No Live Trades CSV saving here
                            if ticker not in [s['ticker'] for s in self.today_signals]:
                                self.today_signals.append({
                                    'ticker': res['Ticker'],
                                    'sector': res['Sector'],
                                    'regime': res['Regime'],
                                    'entry': res['Target_Entry']
                                })
                        except:
                            pass
                    else:
                        print(f"🚨 LOCAL ALERT: {msg.replace(chr(10), ' | ')}")
                        self.alert_memory[ticker] = new_memory_state

                        # CLEANED: No Live Trades CSV saving here
                        if ticker not in [s['ticker'] for s in self.today_signals]:
                            self.today_signals.append({
                                'ticker': res['Ticker'],
                                'sector': res['Sector'],
                                'regime': res['Regime'],
                                'entry': res['Target_Entry']
                            })

        # --- LIVE CONSOLE DASHBOARD ---
        print_df = pd.DataFrame(signal_results)
        if not print_df.empty:
            print_df = print_df[print_df['Status'] != 'BELOW VWAP/OPEN'].copy()
            if not print_df.empty:
                print_df['sort'] = print_df['Status'].apply(
                    lambda x: 0 if 'BUY' in x else 1)
                print_df = print_df.sort_values(['sort', 'RVol'], ascending=[True, False]).drop(
                    columns=['Scan_Time', 'sort', 'Target_Entry', 'Is_Lone_Wolf'], errors='ignore')
                print(
                    f"\n{'='*105}\n LIVE SCANNER | Time: {datetime.now().strftime('%H:%M:%S')}\n{'='*105}")
                print(print_df.to_string(index=False))
                print(f"{'='*105}\n")

    def send_eod_report(self):
        if self.eod_report_sent:
            return
        print("\n[*] Generating EOD Performance & MFE/MAE Report...")

        if len(self.today_signals) == 0:
            msg = "📊 v67 ULTIMATE: EOD REPORT\nTotal Signals: 0"
            if self.messenger:
                try:
                    self.messenger.send_message(msg)
                except:
                    pass
            print(msg)
            self.eod_report_sent = True
            return

        wins, losses, pnls, report_data = 0, 0, [], []

        for sig in self.today_signals:
            ticker, target_entry = sig['ticker'], sig['entry']
            trigger_time = self.alert_memory[ticker]['time']
            try:
                full_df = pd.read_parquet(os.path.join(
                    self.cache_path, f"{ticker}.parquet"))
                full_df.columns = [c.lower() for c in full_df.columns]
                if 'price' in full_df.columns and 'close' not in full_df.columns:
                    full_df = full_df.rename(columns={'price': 'close'})
                if 'time' in full_df.columns:
                    full_df['time'] = pd.to_datetime(full_df['time'])

                post_df = full_df[full_df['time'] >= trigger_time]
                if not post_df.empty:
                    fill_col = 'high' if 'high' in post_df.columns else 'close'
                    filled_mask = post_df[fill_col] >= target_entry

                    if not filled_mask.any():
                        continue

                    fill_idx = filled_mask.idxmax()
                    actual_trade_df = post_df.loc[fill_idx:]

                    close_price = actual_trade_df.iloc[-1]['close']
                    mfe_price = actual_trade_df['high'].max(
                    ) if 'high' in actual_trade_df.columns else actual_trade_df['close'].max()
                    mae_price = actual_trade_df['low'].min(
                    ) if 'low' in actual_trade_df.columns else actual_trade_df['close'].min()

                    pnl = (close_price / target_entry) - 1 - self.TOTAL_COST
                    pnls.append(pnl)
                    if pnl > 0:
                        wins += 1
                    else:
                        losses += 1

                    report_data.append({
                        'Date': datetime.now().strftime('%Y-%m-%d'), 'Ticker': ticker, 'Sector': sig.get('sector', 'UNKNOWN'),
                        'Regime': sig.get('regime', 'UNKNOWN'), 'Trigger_Time': trigger_time.strftime('%H:%M:%S'),
                        'Target_Entry': round(target_entry, 2), 'EOD_Close': round(close_price, 2),
                        'Net_PnL_%': round(pnl * 100, 2), 'MFE_%': round(((mfe_price / target_entry) - 1) * 100, 2), 'MAE_%': round(((mae_price / target_entry) - 1) * 100, 2)
                    })
            except:
                continue

        total_executed = len(report_data)
        avg_pnl = (np.mean(pnls) * 100) if pnls else 0.0

        msg = f"📊 v67 ULTIMATE: EOD REPORT\n"
        msg += f"Alerts Fired: {len(self.today_signals)} | Executed Fills: {total_executed}\n"
        msg += f"✅ Est. Wins: {wins}\n"
        msg += f"❌ Est. Losses: {losses}\n"
        msg += f"💰 Avg EOD PnL: {avg_pnl:+.2f}%\n"

        if self.messenger:
            try:
                self.messenger.send_message(msg)
            except:
                pass
        print(msg)

        if report_data:
            report_df = pd.DataFrame(report_data)
            report_path = os.path.join(
                self.report_dir, f"EOD_MFE_MAE_Report_{datetime.now().strftime('%Y%m%d')}.csv")
            report_df.to_csv(report_path, index=False)
            print(f"📁 Detailed MFE/MAE Report saved to: {report_path}")

        self.eod_report_sent = True


# def main_live_loop():
#     CACHE_PATH = '/Users/hiennguyen/Desktop/2023_stocks/stock_data_cache'
#     DAILY_PATH = '/Users/hiennguyen/Library/CloudStorage/GoogleDrive-hien.ngvinh@gmail.com/My Drive/ohlc_adjIntraData/ohlc'
#     ICB_FILE = '/Users/hiennguyen/Desktop/2023_stocks/latest_icb_name.csv'

#     bot = LiveBotV67_Ultimate(CACHE_PATH, DAILY_PATH, ICB_FILE)

#     print("\n" + "*"*60)
#     print("🚀 LIVE BOT V67 ULTIMATE ENGINE (SYNCED WITH BACKTEST)")
#     print("*"*60)
#     print("1. Real-Time VELOCITY & BURST ENGINE is active.")
#     print("2. Sector HOD Decay tracker is active.")
#     print("3. Dynamic Ceiling Protection is active.")
#     print("4. Telemetry actively logging full algorithmic state to Parquet.")
#     print("Press Ctrl+C to stop.\n")

#     blackout_notified = False

#     try:
#         while True:
#             current_time = datetime.now().time()
#             if current_time < time(9, 0):
#                 time_lib.sleep(10)
#                 continue
#             if current_time >= time(15, 0):
#                 if not bot.eod_report_sent:
#                     bot.send_eod_report()
#                 print(
#                     f"[{datetime.now().strftime('%H:%M:%S')}] Market closed. Shutting down scanner.")
#                 break

#             # PRE-LUNCH BLACKOUT TRACKER
#             if bot.MORNING_CUTOFF <= current_time < bot.AFTERNOON_RESUME:
#                 if not blackout_notified:
#                     print(
#                         f"\n[{datetime.now().strftime('%H:%M:%S')}] ⏸️ PRE-LUNCH BLACKOUT ACTIVE.")
#                     print(
#                         f"Bot is temporarily pausing signals for most sectors to avoid midday chop.")
#                     print(
#                         f"Will resume full active scan at {bot.AFTERNOON_RESUME.strftime('%H:%M')}. (Still monitoring DẦU KHÍ)\n")
#                     blackout_notified = True
#             else:
#                 if blackout_notified:
#                     print(
#                         f"\n[{datetime.now().strftime('%H:%M:%S')}] ▶️ BLACKOUT ENDED: Resuming full market scan.\n")
#                     blackout_notified = False
#             # ---------------------------------------------------------
#             # NEW: SYSTEM LATENCY TRACKER
#             # ---------------------------------------------------------
#             start_scan = time_lib.time()
#             bot.scan_market()
#             end_scan = time_lib.time()

#             scan_duration = end_scan - start_scan
#             if scan_duration > 10.0:
#                 print(
#                     f"[!] Warning: Scan took {scan_duration:.2f} seconds. Your Parquet cache may be getting too large.")
#             # bot.scan_market()
#             time_lib.sleep(10)

#     except KeyboardInterrupt:
#         print("\n[!] Shutdown signal received. Exiting scanner.")


def main_live_loop():
    # Variables preserved exactly as provided
    CACHE_PATH = '/Users/hiennguyen/Desktop/2023_stocks/stock_data_cache'
    DAILY_PATH = '/Users/hiennguyen/Library/CloudStorage/GoogleDrive-hien.ngvinh@gmail.com/My Drive/ohlc_adjIntraData/ohlc'
    ICB_FILE = '/Users/hiennguyen/Desktop/2023_stocks/latest_icb_name.csv'

    bot = LiveBotV67_Ultimate(CACHE_PATH, DAILY_PATH, ICB_FILE)

    print("\n" + "*"*60)
    print("🚀 LIVE BOT V67 ULTIMATE ENGINE (SYNCED WITH BACKTEST)")
    print("*"*60)
    print("1. Real-Time VELOCITY & BURST ENGINE is active.")
    print("2. Sector HOD Decay tracker is active.")
    print("3. Dynamic Ceiling Protection is active.")
    print("4. Telemetry actively logging full algorithmic state to Parquet.")
    print("Press Ctrl+C to stop.\n")

    blackout_notified = False

    try:
        while True:
            current_time = datetime.now().time()

            # Pre-market wait
            if current_time < time(9, 0):
                time_lib.sleep(10)
                continue

            # Post-market shutdown
            if current_time >= time(15, 0):
                if not bot.eod_report_sent:
                    bot.send_eod_report()
                print(
                    f"[{datetime.now().strftime('%H:%M:%S')}] Market closed. Shutting down scanner.")
                break

            # PRE-LUNCH BLACKOUT TRACKER
            # Logic Revision: Removed the skip/pause.
            # This block now only handles the console notification status.
            if bot.MORNING_CUTOFF <= current_time < bot.AFTERNOON_RESUME:
                if not blackout_notified:
                    print(
                        f"\n[{datetime.now().strftime('%H:%M:%S')}] ⏸️ TELEGRAM NOTIFICATION BLACKOUT ACTIVE.")
                    print(
                        f"Bot continues scanning for order management/cancellations.")
                    print(
                        f"Will resume full active alerts at {bot.AFTERNOON_RESUME.strftime('%H:%M')}.\n")
                    blackout_notified = True
            else:
                if blackout_notified:
                    print(
                        f"\n[{datetime.now().strftime('%H:%M:%S')}] ▶️ BLACKOUT ENDED: Resuming full market alerts.\n")
                    blackout_notified = False

            # ---------------------------------------------------------
            # SYSTEM LATENCY TRACKER & SCAN EXECUTION
            # ---------------------------------------------------------
            # This block now executes EVERY 10s regardless of blackout
            # to ensure limit orders can be cancelled/managed.
            start_scan = time_lib.time()

            bot.scan_market()

            end_scan = time_lib.time()

            scan_duration = end_scan - start_scan
            if scan_duration > 10.0:
                print(
                    f"[!] Warning: Scan took {scan_duration:.2f} seconds. Your Parquet cache may be getting too large.")

            time_lib.sleep(max(1, 10 - scan_duration))

    except KeyboardInterrupt:
        print("\n[!] Shutdown signal received. Exiting scanner.")


if __name__ == "__main__":
    main_live_loop()
