package com.yangtaoer.autodev.admin;

import android.app.job.JobParameters;
import android.app.job.JobService;

public final class AppUpdateJob extends JobService {
    private JobParameters current;

    @Override
    public boolean onStartJob(JobParameters params) {
        current = params;
        MobileUpdates.check(this, new Runnable() {
            @Override
            public void run() {
                if (current == params) {
                    current = null;
                    jobFinished(params, false);
                }
            }
        });
        return true;
    }

    @Override
    public boolean onStopJob(JobParameters params) {
        current = null;
        return true;
    }
}
