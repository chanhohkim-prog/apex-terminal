import time

if __name__ == "__main__":
    from app.routers.analysis import run_deep_dive_analysis

    t0 = time.time()
    r = run_deep_dive_analysis('AAPL')
    elapsed = time.time() - t0

    print(f"Elapsed Time: {elapsed:.2f}s")
    print(f"Symbol: {r['symbol']}, Price: {r['overview']['currentPrice']}")
    if r["committee"] is None:
        print("Opinion withheld:", r["issues"])
        raise SystemExit(0)
    print(f"DCF Fair Value: {r['committee']['fundamental']['intrinsicValue']}")
    print(f"RSI: {r['technicalIndicators']['rsi']}")
    print(f"CIO Recommendation: {r['committee']['cio']['recommendation']}")
