import java.io.IOException;
import java.io.InputStream;
import java.net.URI;
import java.nio.charset.Charset;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.Base64;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.stream.Stream;
import java.util.stream.Collectors;

import org.sonarsource.sonarlint.core.StandaloneSonarLintEngineImpl;
import org.sonarsource.sonarlint.core.client.api.common.Language;
import org.sonarsource.sonarlint.core.client.api.common.RuleKey;
import org.sonarsource.sonarlint.core.client.api.common.analysis.AnalysisResults;
import org.sonarsource.sonarlint.core.client.api.common.analysis.ClientInputFile;
import org.sonarsource.sonarlint.core.client.api.common.analysis.Issue;
import org.sonarsource.sonarlint.core.client.api.standalone.StandaloneAnalysisConfiguration;
import org.sonarsource.sonarlint.core.client.api.standalone.StandaloneGlobalConfiguration;

/** Run the pinned SonarJava analyzer on two isolated, normalized source trees. */
public final class SonarPreflight {
    private static final class Source implements ClientInputFile {
        private final Path root;
        private final Path path;

        Source(Path root, Path path) {
            this.root = root;
            this.path = path;
        }

        public String getPath() { return path.toString(); }
        public URI uri() { return path.toUri(); }
        public String relativePath() { return root.relativize(path).toString().replace('\\', '/'); }
        public boolean isTest() { return ("/" + relativePath()).contains("/src/test/"); }
        public String language() { return "java"; }
        public Charset getCharset() { return StandardCharsets.UTF_8; }
        public <G> G getClientObject() { return null; }
        public InputStream inputStream() throws IOException { return Files.newInputStream(path); }
        public String contents() throws IOException { return new String(Files.readAllBytes(path), getCharset()); }
    }

    private static String encode(String text) {
        return Base64.getEncoder().encodeToString(text.getBytes(StandardCharsets.UTF_8));
    }

    private static void issue(String tree, Issue issue) {
        if (issue.getInputFile() == null) {
            throw new IllegalStateException("Missing SonarJava file");
        }
        String related = issue.flows().stream().flatMap(flow -> flow.locations().stream())
                .filter(loc -> loc.getInputFile() == issue.getInputFile() && loc.getStartLine() != null)
                .map(loc -> loc.getStartLine().toString()).distinct().collect(Collectors.joining(","));
        System.out.println(String.join("\t", "issue", tree, issue.getRuleKey(), issue.getType(),
                String.valueOf(issue.getStartLine() == null ? 1 : issue.getStartLine()),
                encode(issue.getInputFile().relativePath()), encode(issue.getMessage()), related));
    }

    private static void scan(StandaloneSonarLintEngineImpl engine, List<String> rules, String tree)
            throws IOException {
        Path root = Paths.get(tree).toAbsolutePath();
        if (!Files.isDirectory(root)) {
            return;
        }
        StandaloneAnalysisConfiguration.Builder config = StandaloneAnalysisConfiguration.builder().setBaseDir(root);
        Path libraries = Paths.get("libraries.txt");
        if (Files.isRegularFile(libraries)) {
            String classpath = String.join(",", Files.readAllLines(libraries));
            config.putExtraProperty("sonar.java.libraries", classpath);
            config.putExtraProperty("sonar.java.test.libraries", classpath);
        }
        Set<String> requested = new HashSet<>();
        for (String line : rules) {
            String[] fields = line.split("\t");
            RuleKey key = RuleKey.parse(fields[0]);
            requested.add(fields[0]);
            config.addIncludedRule(key);
            for (int i = 1; i < fields.length; i += 2) {
                config.addRuleParameter(key, fields[i], fields[i + 1]);
            }
        }
        engine.getAllRuleDetails().forEach(rule -> {
            if (!requested.remove(rule.getKey())) {
                config.addExcludedRule(RuleKey.parse(rule.getKey()));
            }
        });
        if (!requested.isEmpty()) {
            System.out.println("missing\t" + String.join(",", requested));
        }
        try (Stream<Path> files = Files.walk(root)) {
            files.filter(Files::isRegularFile).forEach(path -> config.addInputFile(new Source(root, path)));
        }
        AtomicBoolean error = new AtomicBoolean();
        AnalysisResults results = engine.analyze(config.build(), i -> issue(tree, i),
                (msg, level) -> {
                    if ("ERROR".equals(level.name())) {
                        error.set(true);
                    }
                }, null);
        if (error.get() || !results.failedAnalysisFiles().isEmpty()) {
            throw new IllegalStateException("SonarJava failed to analyze input files");
        }
        long analyzed = results.languagePerFile().values().stream().filter("java"::equals).count();
        System.out.println("done\t" + tree + "\t" + analyzed);
    }

    public static void main(String[] args) throws Exception {
        Path work = Paths.get("").toAbsolutePath();
        StandaloneGlobalConfiguration global = StandaloneGlobalConfiguration.builder()
                .setSonarLintUserHome(work.resolve("home")).setWorkDir(work.resolve("work"))
                .addEnabledLanguage(Language.JAVA).addPlugin(Paths.get(args[0]).toUri().toURL()).build();
        StandaloneSonarLintEngineImpl engine = new StandaloneSonarLintEngineImpl(global);
        try {
            List<String> rules = Files.readAllLines(work.resolve("rules.tsv"));
            scan(engine, rules, "baseline");
            scan(engine, rules, "candidate");
        } finally {
            engine.stop();
        }
    }
}
