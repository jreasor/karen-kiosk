package com.valis.karenkiosk;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

public class BootReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        String action = intent.getAction() != null ? intent.getAction() : "";
        if (!Intent.ACTION_BOOT_COMPLETED.equals(action)) {
            return;
        }
        Intent kiosk = new Intent(context, MainActivity.class);
        kiosk.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        context.startActivity(kiosk);
    }
}
