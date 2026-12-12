package io.github.edkimmel.wmo;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.onthegomap.planetiler.config.Arguments;
import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.io.PrintStream;
import java.nio.charset.StandardCharsets;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Runs builds one after another in a single, warm JVM, for interactive tools such as the map
 * editor, which would otherwise pay JVM start-up and JIT warm-up on every build.
 *
 * <p>Started with {@code --worker=true}. Reads one JSON request per line on stdin:
 *
 * <pre>{"id": "b1", "args": {"osm_path": "...", "output": "...", "bounds": "W,S,E,N", ...}}</pre>
 *
 * <p>{@code args} are exactly the command-line arguments of a normal build, without the leading
 * {@code --}. For each request it writes one line to stdout, prefixed so it can't be confused with
 * Planetiler's log output:
 *
 * <pre>@@wmo-worker {"id": "b1", "ok": true, "ms": 812}</pre>
 *
 * <p>or {@code "ok": false} with an {@code "error"}. A failed build doesn't stop the worker. It
 * exits when stdin closes.
 *
 * <p>With {@code "validate_only": "true"} it only checks {@code layer_config} and replies
 * {@code "ok": true} with the {@code "problems"} it found (none when the config is valid).
 */
final class Worker {
  static final String PREFIX = "@@wmo-worker ";

  private Worker() {}

  static void run() throws Exception {
    ObjectMapper json = new ObjectMapper();
    // Planetiler logs to stdout; protocol lines go to the same stream, prefixed, and are flushed.
    PrintStream out = System.out;
    out.println(PREFIX + "{\"ready\":true}");
    out.flush();
    BufferedReader in = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
    String line;
    while ((line = in.readLine()) != null) {
      if (line.isBlank()) continue;
      ObjectNode reply = json.createObjectNode();
      long start = System.nanoTime();
      try {
        JsonNode request = json.readTree(line);
        reply.set("id", request.path("id"));
        Map<String, String> args = new LinkedHashMap<>();
        request.path("args").properties().forEach(e -> args.put(e.getKey(), e.getValue().asText()));
        if ("true".equals(args.get("validate_only"))) {
          List<String> problems = BaseMapProfile.problems(args.getOrDefault("layer_config", ""));
          reply.put("ok", true);
          reply.set("problems", json.valueToTree(problems));
          reply.put("ms", (System.nanoTime() - start) / 1_000_000);
          out.println(PREFIX + json.writeValueAsString(reply));
          out.flush();
          continue;
        }
        if (!args.containsKey("osm_path") || !args.containsKey("output")) {
          throw new IllegalArgumentException("args.osm_path and args.output are required");
        }
        BaseMapProfile.build(Arguments.of(args));
        reply.put("ok", true);
      } catch (LayerConfig.InvalidConfigException e) {
        reply.put("ok", false);
        reply.put("error", "invalid layer config");
        reply.set("problems", json.valueToTree(e.problems()));
      } catch (Throwable e) {
        reply.put("ok", false);
        reply.put("error", e.getClass().getSimpleName() + ": " + e.getMessage());
        if (e instanceof Error && !(e instanceof StackOverflowError)) {
          // OutOfMemoryError and the like leave the JVM in an unknown state: report and exit.
          reply.put("ms", (System.nanoTime() - start) / 1_000_000);
          out.println(PREFIX + json.writeValueAsString(reply));
          out.flush();
          System.exit(3);
        }
      }
      reply.put("ms", (System.nanoTime() - start) / 1_000_000);
      out.println(PREFIX + json.writeValueAsString(reply));
      out.flush();
    }
  }
}
