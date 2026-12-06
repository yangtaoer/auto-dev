package com.yangtaoer.autodev.admin;

import android.content.ContentProvider;
import android.content.ContentValues;
import android.database.Cursor;
import android.database.MatrixCursor;
import android.net.Uri;
import android.os.ParcelFileDescriptor;
import android.provider.OpenableColumns;
import java.io.File;
import java.io.FileNotFoundException;

public final class UpdatePackageProvider extends ContentProvider {
    @Override public boolean onCreate() { return true; }

    @Override
    public String getType(Uri uri) {
        return "/update.apk".equals(uri.getPath()) ? MobileUpdates.APK_TYPE : null;
    }

    @Override
    public Cursor query(Uri uri, String[] projection, String selection, String[] args, String ordering) {
        if (getType(uri) == null) return null;
        MatrixCursor cursor = new MatrixCursor(new String[]{OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE});
        File file = MobileUpdates.updateFile(getContext());
        if (file.isFile()) cursor.addRow(new Object[]{"AutoDev-update.apk", file.length()});
        return cursor;
    }

    @Override
    public ParcelFileDescriptor openFile(Uri uri, String mode) throws FileNotFoundException {
        if (getType(uri) == null || !"r".equals(mode)) throw new FileNotFoundException();
        return ParcelFileDescriptor.open(MobileUpdates.updateFile(getContext()), ParcelFileDescriptor.MODE_READ_ONLY);
    }

    @Override public Uri insert(Uri uri, ContentValues values) { throw new UnsupportedOperationException(); }
    @Override public int delete(Uri uri, String where, String[] values) { throw new UnsupportedOperationException(); }
    @Override public int update(Uri uri, ContentValues values, String where, String[] args) { throw new UnsupportedOperationException(); }
}
