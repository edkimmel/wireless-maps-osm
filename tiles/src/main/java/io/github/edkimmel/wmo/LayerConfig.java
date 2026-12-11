package io.github.edkimmel.wmo;

import com.fasterxml.jackson.annotation.JsonProperty;
import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.DeserializationFeature;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.PropertyNamingStrategies;
import com.fasterxml.jackson.databind.exc.UnrecognizedPropertyException;
import java.io.IOException;
import java.io.InputStream;
import java.io.UncheckedIOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * The layer config: which OSM features go into which layer, at which zooms, with which
 * attributes. The default is config/layers.json (bundled in the jar); its JSON Schema is
 * config/layers.schema.json. Logic that is not a setting (how water classes are derived,
 * shield ranking, innermost-point labels) stays in {@link BaseMapProfile}.
 *
 * <p>Attribute maps give the first zoom at which each attribute is emitted; null means never.
 */
public record LayerConfig(
  @JsonProperty("$schema") String schema,
  Integer version,
  Integer maxzoom,
  Simplify simplify,
  Layers layers
) {

  public static final int VERSION = 1;
  public static final String DEFAULT_RESOURCE = "/layers.json";

  public record Simplify(Double polygonTolerance, Double lineTolerance) {}

  public record Layers(
    Water water,
    Waterway waterway,
    AreaLayer landcover,
    AreaLayer landuse,
    Building building,
    Transportation transportation,
    Place place
  ) {}

  public record Water(Boolean enabled, Integer minzoom, Integer oceanMinzoom, Double minPixelSize,
    Map<String, Integer> attributes) {}

  /** Waterway classes are waterway=* values, mapped to their min zoom. */
  public record Waterway(Boolean enabled, Map<String, Integer> classes, Map<String, Integer> attributes) {}

  /** Class name to the key=value tags that select it; the first matching class wins. */
  public record AreaLayer(Boolean enabled, Integer minzoom, Double minPixelSize, Map<String, List<String>> classes) {}

  public record Building(Boolean enabled, Integer minzoom, Double minPixelSize, Double minPixelSizeBelowMaxzoom,
    Map<String, Integer> attributes) {}

  public record RoadClass(List<String> match, Integer minzoom, Integer nameMinzoom, Integer sort, Boolean shields,
    Boolean transit) {
    boolean hasShields() {
      return Boolean.TRUE.equals(shields);
    }

    boolean hasTransit() {
      return Boolean.TRUE.equals(transit);
    }
  }

  public record Transportation(Boolean enabled, Map<String, RoadClass> classes, Map<String, Integer> attributes,
    Integer maxShields, Integer maxTransitRefs) {}

  public record PlaceClass(Integer minzoom, Integer rank) {}

  public record LabelGrid(Integer maxzoom, Double size, Integer limit) {}

  public record Place(Boolean enabled, Map<String, PlaceClass> classes, Map<String, Integer> attributes,
    LabelGrid labelGrid, Integer bufferPixels) {}

  /** Attributes each layer may list in "attributes" (the rest of its attributes are always emitted). */
  static final Map<String, Set<String>> OPTIONAL_ATTRIBUTES = Map.of(
    "water", Set.of("name"),
    "waterway", Set.of("name"),
    "building", Set.of("height", "min_height", "levels"),
    "transportation", Set.of("subclass", "brunnel", "layer", "oneway", "transit_refs", "transit_colours"),
    "place", Set.of("name_en", "population")
  );

  /** Raised for a config that does not parse or validate; the message lists every problem. */
  public static class InvalidConfigException extends IllegalArgumentException {
    private final List<String> problems;

    InvalidConfigException(List<String> problems) {
      super("Invalid layer config:\n  - " + String.join("\n  - ", problems));
      this.problems = List.copyOf(problems);
    }

    public List<String> problems() {
      return problems;
    }
  }

  private static final ObjectMapper MAPPER = new ObjectMapper()
    .setPropertyNamingStrategy(PropertyNamingStrategies.SNAKE_CASE)
    .enable(DeserializationFeature.FAIL_ON_UNKNOWN_PROPERTIES)
    .enable(DeserializationFeature.FAIL_ON_NULL_FOR_PRIMITIVES)
    .enable(DeserializationFeature.FAIL_ON_TRAILING_TOKENS);

  public static LayerConfig parse(String json) {
    LayerConfig config;
    try {
      config = MAPPER.readValue(json, LayerConfig.class);
    } catch (UnrecognizedPropertyException e) {
      throw new InvalidConfigException(List.of(
        "unknown key \"" + e.getPropertyName() + "\" at " + pointer(e) + " (allowed: " + e.getKnownPropertyIds() + ")"));
    } catch (JsonProcessingException e) {
      throw new InvalidConfigException(List.of(e.getOriginalMessage() + " at " + pointer(e)));
    }
    if (config == null) {
      throw new InvalidConfigException(List.of("config is empty"));
    }
    List<String> problems = config.validate();
    if (!problems.isEmpty()) {
      throw new InvalidConfigException(problems);
    }
    return config;
  }

  public static LayerConfig load(Path path) {
    try {
      return parse(Files.readString(path));
    } catch (IOException e) {
      throw new UncheckedIOException("cannot read layer config " + path, e);
    }
  }

  public static LayerConfig defaults() {
    try (InputStream in = LayerConfig.class.getResourceAsStream(DEFAULT_RESOURCE)) {
      if (in == null) {
        throw new IllegalStateException("default layer config " + DEFAULT_RESOURCE + " is not in the jar");
      }
      return parse(new String(in.readAllBytes(), java.nio.charset.StandardCharsets.UTF_8));
    } catch (IOException e) {
      throw new UncheckedIOException(e);
    }
  }

  private static String pointer(JsonProcessingException e) {
    if (e instanceof com.fasterxml.jackson.databind.JsonMappingException m && !m.getPath().isEmpty()) {
      StringBuilder sb = new StringBuilder();
      for (var ref : m.getPath()) {
        sb.append('/').append(ref.getFieldName() != null ? ref.getFieldName() : ref.getIndex());
      }
      return sb.toString();
    }
    return e.getLocation() == null ? "?" : "line " + e.getLocation().getLineNr();
  }

  // --- validation -------------------------------------------------------------------------

  List<String> validate() {
    List<String> p = new ArrayList<>();
    if (!Integer.valueOf(VERSION).equals(version)) {
      p.add("/version must be " + VERSION);
    }
    int max = 14;
    if (maxzoom == null || maxzoom < 0 || maxzoom > 15) {
      p.add("/maxzoom must be 0-15");
    } else {
      max = maxzoom;
    }
    final int maxZoom = max;
    if (simplify == null) {
      p.add("/simplify is required");
    } else {
      nonNegative(p, "/simplify/polygon_tolerance", simplify.polygonTolerance());
      nonNegative(p, "/simplify/line_tolerance", simplify.lineTolerance());
    }
    if (layers == null) {
      p.add("/layers is required");
      return p;
    }
    var v = new Object() {
      void zoom(String at, Integer z, boolean required) {
        if (z == null) {
          if (required) {
            p.add(at + " is required");
          }
        } else if (z < 0 || z > maxZoom) {
          p.add(at + " must be 0-" + maxZoom + " (got " + z + ")");
        }
      }

      void enabled(String at, Boolean enabled) {
        if (enabled == null) {
          p.add(at + "/enabled is required");
        }
      }

      void attributes(String layer, Map<String, Integer> attributes) {
        String at = "/layers/" + layer + "/attributes";
        if (attributes == null) {
          p.add(at + " is required");
          return;
        }
        for (var e : attributes.entrySet()) {
          if (!OPTIONAL_ATTRIBUTES.get(layer).contains(e.getKey())) {
            p.add(at + ": unknown attribute \"" + e.getKey() + "\" (allowed: " + OPTIONAL_ATTRIBUTES.get(layer) + ")");
          }
          zoom(at + "/" + e.getKey(), e.getValue(), false);
        }
      }

      void match(String at, List<String> tags) {
        if (tags == null || tags.isEmpty()) {
          p.add(at + " needs at least one key=value tag");
          return;
        }
        for (String tag : tags) {
          if (tag == null || !tag.matches("[^=\\s]+=[^=\\s]+")) {
            p.add(at + ": \"" + tag + "\" is not key=value");
          }
        }
      }

      void classesPresent(String at, Map<?, ?> classes) {
        if (classes == null || classes.isEmpty()) {
          p.add(at + " needs at least one class");
        }
      }
    };

    String at = "/layers/water";
    if (layers.water() == null) {
      p.add(at + " is required");
    } else {
      var w = layers.water();
      v.enabled(at, w.enabled());
      v.zoom(at + "/minzoom", w.minzoom(), true);
      v.zoom(at + "/ocean_minzoom", w.oceanMinzoom(), true);
      nonNegative(p, at + "/min_pixel_size", w.minPixelSize());
      v.attributes("water", w.attributes());
    }

    String wat = "/layers/waterway";
    if (layers.waterway() == null) {
      p.add(wat + " is required");
    } else {
      var w = layers.waterway();
      v.enabled(wat, w.enabled());
      v.classesPresent(wat + "/classes", w.classes());
      if (w.classes() != null) {
        w.classes().forEach((cls, z) -> v.zoom(wat + "/classes/" + cls, z, true));
      }
      v.attributes("waterway", w.attributes());
    }

    for (String name : List.of("landcover", "landuse")) {
      String lat = "/layers/" + name;
      AreaLayer a = name.equals("landcover") ? layers.landcover() : layers.landuse();
      if (a == null) {
        p.add(lat + " is required");
        continue;
      }
      v.enabled(lat, a.enabled());
      v.zoom(lat + "/minzoom", a.minzoom(), true);
      nonNegative(p, lat + "/min_pixel_size", a.minPixelSize());
      v.classesPresent(lat + "/classes", a.classes());
      if (a.classes() != null) {
        a.classes().forEach((cls, tags) -> v.match(lat + "/classes/" + cls, tags));
      }
    }

    String bat = "/layers/building";
    if (layers.building() == null) {
      p.add(bat + " is required");
    } else {
      var b = layers.building();
      v.enabled(bat, b.enabled());
      v.zoom(bat + "/minzoom", b.minzoom(), true);
      nonNegative(p, bat + "/min_pixel_size", b.minPixelSize());
      nonNegative(p, bat + "/min_pixel_size_below_maxzoom", b.minPixelSizeBelowMaxzoom());
      v.attributes("building", b.attributes());
    }

    String tat = "/layers/transportation";
    if (layers.transportation() == null) {
      p.add(tat + " is required");
    } else {
      var t = layers.transportation();
      v.enabled(tat, t.enabled());
      v.classesPresent(tat + "/classes", t.classes());
      if (t.classes() != null) {
        Map<String, String> seen = new LinkedHashMap<>();
        t.classes().forEach((cls, c) -> {
          String cat = tat + "/classes/" + cls;
          if (c == null) {
            p.add(cat + " is required");
            return;
          }
          v.match(cat + "/match", c.match());
          if (c.match() != null) {
            for (String tag : c.match()) {
              String other = seen.putIfAbsent(tag, cls);
              if (other != null) {
                p.add(cat + "/match: \"" + tag + "\" is already in class " + other);
              }
            }
          }
          v.zoom(cat + "/minzoom", c.minzoom(), true);
          v.zoom(cat + "/name_minzoom", c.nameMinzoom(), false);
          if (c.sort() == null || c.sort() < 0 || c.sort() > 9) {
            p.add(cat + "/sort must be 0-9");
          }
        });
      }
      v.attributes("transportation", t.attributes());
      range(p, tat + "/max_shields", t.maxShields(), 0, 5);
      range(p, tat + "/max_transit_refs", t.maxTransitRefs(), 0, 32);
    }

    String pat = "/layers/place";
    if (layers.place() == null) {
      p.add(pat + " is required");
    } else {
      var pl = layers.place();
      v.enabled(pat, pl.enabled());
      v.classesPresent(pat + "/classes", pl.classes());
      if (pl.classes() != null) {
        pl.classes().forEach((cls, c) -> {
          if (c == null) {
            p.add(pat + "/classes/" + cls + " is required");
            return;
          }
          v.zoom(pat + "/classes/" + cls + "/minzoom", c.minzoom(), true);
          range(p, pat + "/classes/" + cls + "/rank", c.rank(), 0, 9);
        });
      }
      v.attributes("place", pl.attributes());
      if (pl.labelGrid() == null) {
        p.add(pat + "/label_grid is required");
      } else {
        v.zoom(pat + "/label_grid/maxzoom", pl.labelGrid().maxzoom(), true);
        if (pl.labelGrid().size() == null || pl.labelGrid().size() <= 0) {
          p.add(pat + "/label_grid/size must be > 0");
        }
        range(p, pat + "/label_grid/limit", pl.labelGrid().limit(), 1, 100);
      }
      range(p, pat + "/buffer_pixels", pl.bufferPixels(), 0, 256);
    }
    return p;
  }

  private static void nonNegative(List<String> p, String at, Double value) {
    if (value == null || value < 0 || value.isNaN()) {
      p.add(at + " must be a number >= 0");
    }
  }

  private static void range(List<String> p, String at, Integer value, int min, int max) {
    if (value == null || value < min || value > max) {
      p.add(at + " must be " + min + "-" + max);
    }
  }
}
