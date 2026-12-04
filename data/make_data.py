import numpy as np, pandas as pd
rng = np.random.default_rng(42)
n = 2000
group = rng.choice(["Control", "Variant"], n)
# Illustrative: variant lifts conversion from 10% to 12%
p = np.where(group == "Variant", 0.12, 0.10)
converted = (rng.random(n) < p).astype(int)
# Revenue only for converters
revenue = np.where(converted == 1, np.round(rng.normal(55, 15, n).clip(5, None), 2), 0.0)
age = rng.integers(18, 65, n)
channel = rng.choice(["Email", "Social", "Search"], n, p=[0.4, 0.35, 0.25])
df = pd.DataFrame({"user_id": np.arange(1, n+1), "group": group, "channel": channel,
                   "age": age, "converted": converted, "revenue": revenue})
df.to_csv("campaign_ab_test.csv", index=False)
print(df.shape); print(df.groupby("group")["converted"].agg(["count","mean"]))
