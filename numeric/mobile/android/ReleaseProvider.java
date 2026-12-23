package cn.gqlab.pulse;

import android.content.ContentProvider;
import android.content.ContentValues;
import android.content.Context;
import android.database.Cursor;
import android.database.MatrixCursor;
import android.net.Uri;
import android.os.ParcelFileDescriptor;
import android.provider.OpenableColumns;
import java.io.File;
import java.io.FileNotFoundException;

/** Read-only, per-APK grants for the system installer. No directory access. */
public final class ReleaseProvider extends ContentProvider {
    static final String MIME = "application/vnd.android.package-archive";
    private static final String PREFIX = "content://cn.gqlab.pulse.updates/";
    static File directory(Context c) { return new File(c.getCacheDir(), "releases"); }
    static Uri uri(String hash) { return Uri.parse(PREFIX + hash + ".apk"); }
    private File resolve(Uri uri) {
        String n = uri.getLastPathSegment();
        if (n == null || !n.matches("[a-f0-9]{64}[.]apk") || !(PREFIX + n).equals(uri.toString()))
            throw new IllegalArgumentException("Unknown package");
        return new File(directory(getContext()), n);
    }

    @Override public boolean onCreate() { return true; }
    @Override public String getType(Uri uri) { resolve(uri); return MIME; }
    @Override public ParcelFileDescriptor openFile(Uri uri, String mode) throws FileNotFoundException {
        if (!"r".equals(mode)) throw new FileNotFoundException("Read only");
        return ParcelFileDescriptor.open(resolve(uri), ParcelFileDescriptor.MODE_READ_ONLY);
    }
    @Override public Cursor query(Uri uri, String[] projection, String sel, String[] args, String sort) {
        File apk = resolve(uri);
        String[] names = projection == null
                ? new String[]{OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE} : projection;
        MatrixCursor cursor = new MatrixCursor(names);
        if (apk.isFile()) {
            MatrixCursor.RowBuilder row = cursor.newRow();
            for (String col : names) {
                if (OpenableColumns.DISPLAY_NAME.equals(col)) row.add("QuantPulse.apk");
                else if (OpenableColumns.SIZE.equals(col)) row.add(apk.length());
                else row.add(null);
            }
        }
        return cursor;
    }
    @Override public Uri insert(Uri uri, ContentValues values) { throw new UnsupportedOperationException(); }
    @Override public int update(Uri uri, ContentValues values, String where, String[] args) { throw new UnsupportedOperationException(); }
    @Override public int delete(Uri uri, String where, String[] args) { throw new UnsupportedOperationException(); }
}
