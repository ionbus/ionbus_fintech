"""Compare daily ES 1 closing prices before and after roll adjustment."""

import marimo

__generated_with = "0.25.2"
app = marimo.App(width="full")

with app.setup:
    import datetime as dt
    import sys
    from pathlib import Path

    import marimo as mo

    import pandas as pd
    from ionbus_parquet_cache import CacheRegistry

    # The repository root is the package directory.
    _parent = str(Path(__file__).resolve().parents[1])
    if _parent not in sys.path:
        sys.path.insert(0, _parent)

    from ionbus_fintech.futures_roll import ( # noqa: E402
        Adjustment,
        Anchor,
        get_roll_info,
        get_rolled_series,
        get_rolls,
    )


@app.cell
def _():
    cache_dir = Path.home() / "data" / "futures_parquet_cache"
    root = "ES.Index"
    series_number = 1
    schedule_name = "Charles 1"
    return cache_dir, root, schedule_name, series_number


@app.cell(hide_code=True)
def _():
    adjustment = mo.ui.radio(
        [Adjustment.ADDITIVE.value, Adjustment.MULTIPLICATIVE.value],
        value=Adjustment.MULTIPLICATIVE.value,
        inline=True,
        label="Adjustment",
    )
    anchor = mo.ui.radio(
        [Anchor.START.value, Anchor.END.value, "date"],
        value=Anchor.END.value,
        inline=True,
        label="Anchor",
    )
    anchor_date = mo.ui.date(value="2010-01-04", label="Anchor date")
    mo.vstack([adjustment, anchor], justify="start", gap=2)
    return adjustment, anchor, anchor_date


@app.cell(hide_code=True)
def _(anchor, anchor_date):
    mo.vstack([anchor_date] if anchor.value == "date" else [])
    return


@app.cell
def _(cache_dir):
    _registry = CacheRegistry.instance(futures=cache_dir)
    _daily = _registry.get_dataset("futures.daily.choweric")
    if _daily is None:
        raise ValueError("Daily futures dataset is unavailable")
    _daily.refresh()
    daily = _daily.pyarrow_dataset()
    rolls = get_rolls()
    return daily, rolls


@app.cell
def _(anchor, anchor_date, rolls, root, schedule_name, series_number):
    roll_info = get_roll_info(
        root,
        series_number,
        schedule_name,
        rolls=rolls,
        anchor=(
            anchor_date.value
            if anchor.value == "date"
            else Anchor(anchor.value)
        ),
    )
    return (roll_info,)


@app.cell
def _(adjustment, daily, roll_info):
    before = dt.datetime.now()
    prices = get_rolled_series(
        daily, roll_info, adjustment=Adjustment(adjustment.value)
    )
    duration = (dt.datetime.now() - before).total_seconds()
    print(f"{duration:.3f} seconds")
    prices["date"] = pd.to_datetime(prices["date"])
    if prices.empty or not prices.date.is_unique:
        raise ValueError("Expected one active contract per trading date")
    return (prices,)


@app.cell(hide_code=True)
def _(prices, root, schedule_name, series_number):
    mo.md(f"""
        # {root} {series_number} · Close vs. adjusted close

        **{schedule_name}** · {len(prices):,} daily bars ·
        {prices.date.min():%d %b %Y} – {prices.date.max():%d %b %Y}

        The close follows the active contract. The anchor keeps the first,
        last or selected date’s contract unchanged. The roll schedule
        determines the anchor even if the selected date has no bar.
        Additive adjustment uses price
        gaps and multiplicative adjustment uses price ratios.
        """)
    return


@app.cell(hide_code=True)
def _(prices, root, series_number):
    fig = prices.plot(
        title=f"{root.replace('.',' ')} {series_number} Rolled Series",
        x="date",
        y=["close", "adjusted_close"],
        backend="plotly",
        hover_data=["contract_id"],
        labels={
            "value": "Index points",
            "variable": "Series",
            "date": "Date",
        },
        color_discrete_sequence=["#2463B5", "#C24E19"],
        template="plotly_white",
    )
    fig.update_layout(
        legend={"orientation": "h", "y": 1.02, "yanchor": "bottom"},
        hovermode="x unified",
    )
    mo.ui.plotly(fig)
    return


@app.cell
def _(roll_info):
    mo.ui.table(roll_info)
    return


if __name__ == "__main__":
    app.run()
