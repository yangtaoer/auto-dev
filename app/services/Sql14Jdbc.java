import java.io.*;
import java.nio.charset.StandardCharsets;
import java.sql.*;
import java.util.Base64;

/** One transaction per contiguous DML group. DM7 DDL has its own commit boundary. */
public final class Sql14Jdbc {
    private static String value(BufferedReader in) throws IOException {
        return new String(Base64.getDecoder().decode(in.readLine()), StandardCharsets.UTF_8);
    }

    public static void main(String[] args) throws Exception {
        BufferedReader in = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        String user = value(in);
        Class.forName("dm.jdbc.driver.DmDriver");
        try (Connection db = DriverManager.getConnection("jdbc:dm://127.0.0.1:15236/NETORDER", user, value(in));
             Statement st = db.createStatement()) {
            db.setAutoCommit(false);
            st.setQueryTimeout(90);
            try (ResultSet rows = st.executeQuery("SELECT USER FROM DUAL")) {
                if (!rows.next() || !user.equals(rows.getString(1))) return;
            }
            // Force normal unqualified names into the selected business schema.
            if (!user.matches("[A-Z0-9_]+_OPCARD")) return;
            st.execute("SET SCHEMA " + user);
            System.out.println("READY");
            String count;
            while ((count = in.readLine()) != null) {
                int size = Integer.parseInt(count);
                String[] batch = new String[size];
                for (int i = 0; i < size; i++) batch[i] = value(in);
                int offset = 0;
                long affected = 0;
                try {
                    for (; offset < size; offset++) {
                        int updated = st.executeUpdate(batch[offset]);
                        affected += Math.max(0, updated);
                    }
                } catch (SQLException ex) {
                    db.rollback();
                    System.out.println("FAIL " + offset + " " + ex.getErrorCode());
                    return;
                }
                db.commit();
                System.out.println("OK " + affected);
            }
        } catch (SQLException ex) {
            System.out.println("DB_ERROR " + ex.getErrorCode());
        }
    }
}
