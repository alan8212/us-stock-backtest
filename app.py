import streamlit as st
import yfinance as yf
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots
from datetime import datetime, timedelta
from tvDatafeed import TvDatafeed, Interval

# --- 頁面設定 ---
st.set_page_config(page_title="美股左側狙擊 (分批進場版)", layout="wide", page_icon="🎯")

# --- CSS 優化 ---
st.markdown("""
<style>
    .stButton>button { background-color: #FF4B4B; color: white; width: 100%; border-radius: 5px; font-weight: bold;}
    .status-box { padding: 15px; border-radius: 8px; text-align: center; margin-bottom: 20px; font-weight: bold; font-size: 1.1em; }
    .status-wait { background-color: #2b2b2b; color: #FFA500; border: 1px solid #FFA500; }
    .status-bought { background-color: #1E3A28; color: #00CC96; border: 1px solid #00CC96; box-shadow: 0 0 10px #00CC96; }
</style>
""", unsafe_allow_html=True)

st.title("🎯 美股左側狙擊策略 (分批進場 + 高精度圖表)")

# --- 側邊欄 ---
with st.sidebar:
    st.header("⚙️ 參數設定")
    
    st.subheader("1. 資金與時間")
    start_date = st.date_input("開始日期", datetime(2018, 1, 1))
    end_date = st.date_input("結束日期", datetime.now())
    initial_capital = st.number_input("初始總資金 (USD)", value=10000, step=1000)

    st.subheader("2. 資金控管 (新功能 🔥)")
    max_entries = st.number_input("分幾次進場?", min_value=1, max_value=10, value=1, help="例如設為4，總資金$10000會分成四筆$2500買入")
    cooldown_days = st.number_input("加碼冷卻天數", min_value=0, max_value=60, value=5, help="買入一次後，至少要隔幾天，若條件依然滿足才允許買下一筆")

    st.subheader("3. 買入門檻")
    buy_vix = st.slider("VIX > ?", 20, 80, 30)
    buy_s5tw = st.slider("S5TW (20MA) < ?%", 1, 50, 15)
    buy_s5fi = st.slider("S5FI (50MA) < ?%", 1, 50, 10)
    
    st.subheader("4. 觸發邏輯")
    strict_mode = st.checkbox("✅ 必須「同時滿足」所有條件", value=False)
    
    with st.expander("TradingView 帳號"):
        tv_user = st.text_input("使用者名稱")
        tv_pass = st.text_input("密碼", type="password")

    run_btn = st.button("開始回測 🚀")

# --- 數據處理 ---
def calculate_rsi(series, period=14):
    delta = series.diff()
    gain = (delta.where(delta > 0, 0)).rolling(window=period).mean()
    loss = (-delta.where(delta < 0, 0)).rolling(window=period).mean()
    rs = gain / loss
    return 100 - (100 / (1 + rs))

def fetch_data(start, end, user, password):
    with st.spinner('正在獲取數據...'):
        fetch_start = start - timedelta(days=365)
        
        df = yf.download(["SPY", "^VIX"], start=fetch_start, end=end, progress=False)
        if isinstance(df.columns, pd.MultiIndex):
            df = df.xs('Close', level=0, axis=1)
        df.rename(columns={'^VIX': 'VIX', 'SPY': 'Close'}, inplace=True)
        df.index = pd.to_datetime(df.index).normalize()

        s5tw_data, s5fi_data = None, None
        try:
            tv = TvDatafeed(user, password) if user and password else TvDatafeed()
            s5tw_data = tv.get_hist(symbol="S5TW", exchange="INDEX", interval=Interval.in_daily, n_bars=6000)
            s5fi_data = tv.get_hist(symbol="S5FI", exchange="INDEX", interval=Interval.in_daily, n_bars=6000)
        except:
            pass

        if s5tw_data is not None:
            s5tw_data = s5tw_data[['close']].rename(columns={'close': 'S5TW'})
            s5tw_data.index = pd.to_datetime(s5tw_data.index).normalize()
            df = df.join(s5tw_data, how='left')
        else:
            df['S5TW'] = calculate_rsi(df['Close'], 14)

        if s5fi_data is not None:
            s5fi_data = s5fi_data[['close']].rename(columns={'close': 'S5FI'})
            s5fi_data.index = pd.to_datetime(s5fi_data.index).normalize()
            df = df.join(s5fi_data, how='left')
        else:
            df['S5FI'] = calculate_rsi(df['Close'], 50)

        df.dropna(inplace=True)
        mask = (df.index >= pd.Timestamp(start)) & (df.index <= pd.Timestamp(end))
        return df.loc[mask].copy()

# --- 核心策略 (分批進場邏輯) ---
def run_strategy(df, capital, b_vix, b_s5tw, b_s5fi, strict, max_entries, cooldown):
    cash = capital
    position = 0
    batch_size = capital / max_entries # 每筆資金
    
    df['Signal'] = 0 # 1=Buy
    df['Portfolio'] = capital
    df['Invested_Pct'] = 0.0 # 紀錄倉位百分比
    
    entries_made = 0 # 目前買了幾次
    last_entry_date = None # 上次買入日期
    
    buy_records = [] # 紀錄買入詳情
    
    for i in range(len(df)):
        current_date = df.index[i]
        price = df['Close'].iloc[i]
        vix = df['VIX'].iloc[i]
        s5tw = df['S5TW'].iloc[i]
        s5fi = df['S5FI'].iloc[i]
        
        # 判斷是否還有子彈
        if entries_made < max_entries:
            # 檢查冷卻時間
            can_trade = True
            if last_entry_date is not None:
                days_since_last = (current_date - last_entry_date).days
                if days_since_last < cooldown:
                    can_trade = False
            
            if can_trade:
                # 檢查指標
                c_vix = vix > b_vix
                c_tw = s5tw < b_s5tw
                c_fi = s5fi < b_s5fi
                
                is_buy = False
                reasons = []

                if strict:
                    if c_vix and c_tw and c_fi:
                        is_buy = True
                        reasons = [f"VIX>{b_vix}", f"S5TW<{b_s5tw}", f"S5FI<{b_s5fi}"]
                else:
                    if c_vix: reasons.append(f"VIX({vix:.1f})")
                    if c_tw: reasons.append(f"S5TW({s5tw:.1f})")
                    if c_fi: reasons.append(f"S5FI({s5fi:.1f})")
                    if len(reasons) > 0: is_buy = True

                if is_buy:
                    # 執行買入 (使用一份資金)
                    shares_to_buy = batch_size / price
                    position += shares_to_buy
                    cash -= batch_size
                    
                    entries_made += 1
                    last_entry_date = current_date
                    
                    df.iloc[i, df.columns.get_loc('Signal')] = 1
                    buy_records.append({
                        'Date': current_date.strftime('%Y-%m-%d'),
                        'Price': price,
                        'Reason': " + ".join(reasons),
                        'Batch': f"{entries_made}/{max_entries}"
                    })
        
        # 更新每日資產
        current_val = cash + (position * price)
        df.iloc[i, df.columns.get_loc('Portfolio')] = current_val
        df.iloc[i, df.columns.get_loc('Invested_Pct')] = (entries_made / max_entries) * 100
        
    return df, entries_made, buy_records

# --- 收益計算 ---
def get_period_ret(df, days):
    if len(df) < days: return 0
    now = df['Portfolio'].iloc[-1]
    prev = df['Portfolio'].iloc[-days]
    return ((now - prev) / prev) * 100 if prev != 0 else 0

# --- 主程式 ---
if run_btn:
    data = fetch_data(start_date, end_date, tv_user, tv_pass)
    
    if len(data) > 0:
        res, count, records = run_strategy(data, initial_capital, buy_vix, buy_s5tw, buy_s5fi, strict_mode, max_entries, cooldown_days)
        
        final_val = res['Portfolio'].iloc[-1]
        total_ret = ((final_val - initial_capital) / initial_capital) * 100
        
        # 狀態顯示
        if count > 0:
            st.markdown(f"""
            <div class="status-box status-bought">
                ✅ 已進場 {count}/{max_entries} 筆資金<br>
                目前持倉比例: {(count/max_entries)*100:.0f}%
            </div>
            """, unsafe_allow_html=True)
        else:
            st.markdown(f"""
            <div class="status-box status-wait">
                ⚠️ 區間內未觸發任何買入
            </div>
            """, unsafe_allow_html=True)

        col1, col2, col3, col4 = st.columns(4)
        col1.metric("最終資產", f"${final_val:,.0f}", f"{total_ret:.2f}%")
        col2.metric("近半年收益", f"{get_period_ret(res, 126):.2f}%")
        col3.metric("近一年收益", f"{get_period_ret(res, 252):.2f}%")
        col4.metric("總交易次數", f"{count} 次")

        # --- 圖表區 (高精度日期) ---
        fig = make_subplots(rows=3, cols=1, shared_xaxes=True, vertical_spacing=0.06,
                            row_heights=[0.5, 0.25, 0.25],
                            subplot_titles=("資產變化 (黃星=買入點)", "廣度指標 (S5TW/S5FI)", "VIX 恐慌指數"))

        # 1. 資產 & 買點
        # hovertemplate 用於定義滑鼠移上去時顯示的格式
        fig.add_trace(go.Scatter(
            x=res.index, y=res['Portfolio'], name='資產', 
            line=dict(color='#00CC96', width=3),
            hovertemplate="<b>日期: %{x|%Y-%m-%d}</b><br>資產: $%{y:,.0f}<extra></extra>"
        ), row=1, col=1)
        
        if count > 0:
            buys = res[res['Signal'] == 1]
            fig.add_trace(go.Scatter(
                x=buys.index, y=buys['Portfolio'], mode='markers', 
                marker=dict(color='yellow', size=12, symbol='star', line=dict(width=1, color='white')),
                name='買入點',
                hovertemplate="<b>買入日期: %{x|%Y-%m-%d}</b><br>資產: $%{y:,.0f}<extra></extra>"
            ), row=1, col=1)
        
        # 2. 廣度 (增加日期顯示)
        fig.add_trace(go.Scatter(
            x=res.index, y=res['S5TW'], name='S5TW', line=dict(color='cyan', width=1),
            hovertemplate="日期: %{x|%Y-%m-%d}<br>S5TW: %{y:.2f}<extra></extra>"
        ), row=2, col=1)
        fig.add_trace(go.Scatter(
            x=res.index, y=res['S5FI'], name='S5FI', line=dict(color='magenta', width=1),
            hovertemplate="日期: %{x|%Y-%m-%d}<br>S5FI: %{y:.2f}<extra></extra>"
        ), row=2, col=1)
        fig.add_hline(y=buy_s5tw, line_dash="dot", line_color="cyan", row=2, col=1)
        fig.add_hline(y=buy_s5fi, line_dash="dot", line_color="magenta", row=2, col=1)

        # 3. VIX (增加日期顯示)
        fig.add_trace(go.Scatter(
            x=res.index, y=res['VIX'], name='VIX', line=dict(color='orange', width=1),
            hovertemplate="日期: %{x|%Y-%m-%d}<br>VIX: %{y:.2f}<extra></extra>"
        ), row=3, col=1)
        fig.add_hline(y=buy_vix, line_dash="dot", line_color="red", row=3, col=1)

        # 全局設定 X軸格式
        fig.update_xaxes(
            tickformat="%Y-%m-%d", 
            showspikes=True, spikemode="across", spikethickness=1, spikecolor="gray", # 十字線效果
            showgrid=True, gridcolor='#333'
        )
        
        fig.update_layout(
            height=850, 
            template="plotly_dark", 
            hovermode="x unified" # 讓三個圖表的數據在同一條垂直線上同時顯示
        )
        
        st.plotly_chart(fig, use_container_width=True)

        # 顯示交易紀錄
        if records:
            with st.expander("📋 查看詳細交易紀錄 (點擊展開)", expanded=True):
                rec_df = pd.DataFrame(records)
                st.table(rec_df)

    else:
        st.error("無數據，請檢查日期設定。")
        #python -m streamlit run app.py
