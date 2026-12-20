package com.eink.monitor;

import android.content.Context;
import android.content.Intent;
import android.util.Log;
import android.view.InputDevice;
import android.view.KeyEvent;
import android.view.MotionEvent;
import android.view.View;

import java.lang.reflect.Field;
import java.lang.reflect.Method;

public final class TopSirHardware {
    private static final String TAG = "TopSirHardware";

    public static final int KEYCODE_ONYX_WAKEUP = 211;
    public static final int KEYCODE_ONYX_FORCE_WAKEUP = 212;
    public static final int KEYCODE_HANVON_SCRIBBLER = 213;
    public static final int KEYCODE_HANVON_ERASER = 214;

    private static final int DEFAULT_MODE_GU = 2;
    private static final int DEFAULT_MODE_REGAL = 3;
    private static final int DEFAULT_MODE_A2_PERF = 4;
    private static final int DEFAULT_MODE_GC = 98; // 0x62

    private Method mSetWaveformAndScheme;
    private Method mResetWaveformAndScheme;
    private Method mSupportRegal;
    private Method mApplyApplicationFastMode;

    private Method mAddUpdateRegion;
    private Method mSetDefaultUpdateMode;
    private Method mFullRefreshScreen;
    private Method mRefreshScreenRegion;
    private Method mRefreshScreenMode;

    private int modeGU = DEFAULT_MODE_GU;
    private int modeRegal = DEFAULT_MODE_REGAL;
    private int modeA2Perf = DEFAULT_MODE_A2_PERF;
    private int modeGC = DEFAULT_MODE_GC;

    private boolean epdAvailable = false;
    private boolean regalSupported = false;
    private boolean a2Locked = false;

    public TopSirHardware() {
        try {
            Class<?> vc = View.class;

            modeGU = getIntField(vc, "UI_GU_MODE", DEFAULT_MODE_GU);
            int regal = getIntField(vc, "EINK_WAVEFORM_MODE_REAGL", -1);
            if (regal < 0) {
                regal = getIntField(vc, "UI_GC4_MODE", DEFAULT_MODE_REGAL);
            }
            modeRegal = regal;
            modeA2Perf = getIntField(vc, "UI_A2_PERFORMANCE_MODE", DEFAULT_MODE_A2_PERF);
            modeGC = getIntField(vc, "UI_GC_MODE", DEFAULT_MODE_GC);

            mSetWaveformAndScheme = findMethod(vc, "setWaveformAndScheme", int.class, int.class, int.class);
            mResetWaveformAndScheme = findMethod(vc, "resetWaveformAndScheme");
            mSupportRegal = findMethod(vc, "supportRegal");
            mApplyApplicationFastMode = findMethod(vc, "applyApplicationFastMode",
                    String.class, boolean.class, boolean.class);

            mAddUpdateRegion = findMethod(vc, "addUpdateRegion", int.class, String.class);
            mSetDefaultUpdateMode = findMethod(vc, "setDefaultUpdateMode", int.class);
            mFullRefreshScreen = findMethod(vc, "fullRefreshScreen");
            mRefreshScreenRegion = findMethod(vc, "refreshScreen",
                    int.class, int.class, int.class, int.class, int.class);
            mRefreshScreenMode = findMethod(vc, "refreshScreen", int.class);

            if (mSupportRegal != null) {
                try {
                    Object res = mSupportRegal.invoke(null);
                    regalSupported = (res instanceof Boolean) && ((Boolean) res).booleanValue();
                } catch (Throwable ignored) {
                    regalSupported = false;
                }
            }

            epdAvailable = (mSetWaveformAndScheme != null
                    || mResetWaveformAndScheme != null
                    || mAddUpdateRegion != null
                    || mSetDefaultUpdateMode != null
                    || mFullRefreshScreen != null
                    || mRefreshScreenRegion != null
                    || mRefreshScreenMode != null
                    || mSupportRegal != null);

            Log.i(TAG, "Init: " + getHardwareSummary()
                    + " fastMode=" + (mApplyApplicationFastMode != null));
        } catch (Throwable t) {
            epdAvailable = false;
            regalSupported = false;
            Log.w(TAG, "Onyx EPDC init skipped: " + t);
        }
    }

    private static Method findMethod(Class<?> c, String name, Class<?>... params) {
        try {
            Method m = c.getMethod(name, params);
            m.setAccessible(true);
            return m;
        } catch (Throwable ignored) {
        }
        try {
            Method m = c.getDeclaredMethod(name, params);
            m.setAccessible(true);
            return m;
        } catch (Throwable ignored) {
            return null;
        }
    }

    private static int getIntField(Class<?> c, String name, int defVal) {
        try {
            Field f = c.getField(name);
            f.setAccessible(true);
            return f.getInt(null);
        } catch (Throwable ignored) {
        }
        try {
            Field f = c.getDeclaredField(name);
            f.setAccessible(true);
            return f.getInt(null);
        } catch (Throwable ignored) {
            return defVal;
        }
    }

    public boolean isEpdAvailable() {
        return epdAvailable;
    }

    public boolean isRegalSupported() {
        return regalSupported;
    }

    public String getHardwareSummary() {
        return "avail=" + epdAvailable
                + " regal=" + regalSupported
                + " A2Lock=" + (mSetWaveformAndScheme != null && mResetWaveformAndScheme != null)
                + " addRegion=" + (mAddUpdateRegion != null)
                + " fullRefresh=" + (mFullRefreshScreen != null)
                + " GU=" + modeGU
                + " REAGL=" + modeRegal
                + " A2=" + modeA2Perf
                + " GC=" + modeGC;
    }

    public void setHardwareA2Locked(View target, boolean locked) {
        if (!epdAvailable) {
            a2Locked = false;
            return;
        }
        if (a2Locked == locked) {
            return;
        }
        try {
            if (locked) {
                if (mSetWaveformAndScheme != null) {
                    mSetWaveformAndScheme.invoke(null, modeA2Perf, -1, Integer.MAX_VALUE);
                    a2Locked = true;
                }
            } else {
                if (mResetWaveformAndScheme != null) {
                    mResetWaveformAndScheme.invoke(null);
                }
                a2Locked = false;
            }
        } catch (Throwable t) {
            Log.w(TAG, "setHardwareA2Locked(" + locked + ") failed: " + t);
            if (!locked) {
                a2Locked = false;
            }
        }
    }

    public void prepareNextDrawWaveform(View target, String waveHint, int rx, int ry, int rw, int rh, boolean forceGc16) {
        if (!epdAvailable) {
            return;
        }
        if ("a2".equals(waveHint) && !forceGc16) {
            setHardwareA2Locked(target, true);
            return;
        }

        setHardwareA2Locked(target, false);
        if (target == null) {
            return;
        }

        int mode;
        if (forceGc16 || "gc16".equals(waveHint)) {
            mode = modeGC;
        } else if ("regal".equals(waveHint)) {
            mode = (regalSupported && modeRegal >= 0) ? modeRegal : modeGU;
        } else {
            mode = modeGU;
        }

        String reason = (waveHint != null) ? waveHint : "gu";
        if (mAddUpdateRegion != null) {
            try {
                mAddUpdateRegion.invoke(target, mode, reason);
                return;
            } catch (Throwable t) {
                Log.w(TAG, "addUpdateRegion failed, fallback to setDefaultUpdateMode: " + t);
            }
        }
        if (mSetDefaultUpdateMode != null) {
            try {
                mSetDefaultUpdateMode.invoke(target, mode);
            } catch (Throwable t) {
                Log.w(TAG, "setDefaultUpdateMode failed: " + t);
            }
        }
    }

    public void performFullGc16Refresh(View target) {
        setHardwareA2Locked(target, false);
        if (!epdAvailable || target == null) {
            return;
        }

        if (mFullRefreshScreen != null) {
            try {
                mFullRefreshScreen.invoke(target);
                return;
            } catch (Throwable t) {
                Log.w(TAG, "fullRefreshScreen failed: " + t);
            }
        }
        if (mRefreshScreenMode != null && modeGC >= 0) {
            try {
                mRefreshScreenMode.invoke(target, modeGC);
                return;
            } catch (Throwable t) {
                Log.w(TAG, "refreshScreen(mode) failed: " + t);
            }
        }
        if (mRefreshScreenRegion != null && modeGC >= 0) {
            try {
                int[] loc = new int[2];
                target.getLocationOnScreen(loc);
                int w = target.getWidth();
                int h = target.getHeight();
                if (w > 0 && h > 0) {
                    mRefreshScreenRegion.invoke(target, loc[0], loc[1], w, h, modeGC);
                }
            } catch (Throwable t) {
                Log.w(TAG, "refreshScreen(region, mode) failed: " + t);
            }
        }
    }

    public static void setSystemStatusBarHidden(Context ctx, boolean hidden) {
        if (ctx == null) {
            return;
        }
        try {
            ctx.sendBroadcast(new Intent(hidden ? "hide_status_bar" : "show_status_bar"));
        } catch (Throwable t) {
            Log.w(TAG, "setSystemStatusBarHidden(" + hidden + ") failed: " + t);
        }
    }

    public static boolean isHanvonStylus(MotionEvent ev) {
        if (ev == null) {
            return false;
        }
        try {
            InputDevice dev = ev.getDevice();
            if (dev != null && "hanvon_tp".equals(dev.getName())) {
                return true;
            }
            if (ev.getPointerCount() > 0 && ev.getToolType(0) == MotionEvent.TOOL_TYPE_STYLUS) {
                return true;
            }
        } catch (Throwable ignored) {
        }
        return false;
    }

    public static boolean isPagePrevKey(int keyCode) {
        return keyCode == KeyEvent.KEYCODE_PAGE_UP || keyCode == KeyEvent.KEYCODE_VOLUME_UP;
    }

    public static boolean isPageNextKey(int keyCode) {
        return keyCode == KeyEvent.KEYCODE_PAGE_DOWN || keyCode == KeyEvent.KEYCODE_VOLUME_DOWN;
    }
}
