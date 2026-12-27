import math, numpy as np, json, sys
from pystarlight import tessocc as to, tesscut as tc
logs=[]
f, j, p = to.run("mast_data/488_Kreusa_s0072_ffi", diameter_km=168, log=lambda s: logs.append(s))
print("\n".join(logs))
st=f.stamp; D=st["data"]; M=st["model"]; n=st["n"]
mid=f.curves["mid"]; dist=f.curves["dist_px"]
r=(D-M)
# noise model per pixel
deadc=0.792; T=200
sig=np.sqrt(np.clip(D,0,None)*T*deadc + 100*deadc*100)/(T*deadc)
z=r/sig
chi_k=np.nansum(z**2,axis=(1,2))/(n*n)
print("\nchi2/px per cadence by distance bin:")
for a,b in [(0,1),(1,2),(2,3),(3,4),(4,6),(6,99)]:
    m=(dist>=a)&(dist<b)
    if m.any(): print(f"  {a}-{b} px: {m.sum():3d} cad, chi2/px {np.median(chi_k[m]):.2f} (mean {chi_k[m].mean():.2f})")
q=dist>6
print("\nquiet residual mean image (z):"); print(np.round(np.nanmean(z[q],axis=0),2))
print("quiet residual rms image (z):"); print(np.round(np.nanstd(z[q],axis=0),2))
# temporal correlation of residuals (pointing jitter?): sum of resid per cadence
s=np.nansum(r,axis=(1,2)); print("\nsum resid per cadence rms e/s", np.nanstd(s[q]))
# common-mode shift: correlate residual with template gradient
tmp=np.nanmedian(D[q],axis=0); tmp=tmp-np.nanmedian(tmp)
gy,gx=np.gradient(tmp)
A=np.column_stack([gx.ravel(),gy.ravel()])
sh=np.array([np.linalg.lstsq(A,r[k].ravel(),rcond=None)[0] for k in range(len(r))])
print("apparent per-cadence shift px: rms x %.4f y %.4f"%tuple(np.nanstd(sh[q],axis=0)))
red=[np.nansum(((r[k]-(A@sh[k]).reshape(n,n))/sig[k])**2)/(n*n) for k in range(len(r))]
print("chi2/px quiet after removing a shift per cadence: %.2f (before %.2f)"%(np.median(np.array(red)[q]),np.median(chi_k[q])))
np.savez("diag.npz",D=D,M=M,mid=mid,dist=dist,sh=sh)
print("star_fit", f.star_fit)
