package io.github.edkimmel.wmo;

import com.onthegomap.planetiler.FeatureCollector;
import com.onthegomap.planetiler.FeatureMerge;
import com.onthegomap.planetiler.Planetiler;
import com.onthegomap.planetiler.Profile;
import com.onthegomap.planetiler.VectorTile;
import com.onthegomap.planetiler.config.Arguments;
import com.onthegomap.planetiler.geo.GeometryException;
import com.onthegomap.planetiler.reader.SourceFeature;
import com.onthegomap.planetiler.reader.osm.OsmElement;
import com.onthegomap.planetiler.reader.osm.OsmReader;
import com.onthegomap.planetiler.reader.osm.OsmRelationInfo;
import com.onthegomap.planetiler.util.ZoomFunction;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.regex.Pattern;

/**
 * Base map profile for wireless-maps-osm.
 *
 * <p>Builds a city base map from OpenStreetMap only. The schema (documented in SCHEMA.md) is
 * deliberately free of points of interest: POIs are drawn by the app's own dynamic layer, so
 * this profile emits place names, streets, transit lines, water, land cover and buildings.
 *
 * <p>The settings (classes, zooms, attribute gates, simplification, label grid) come from a
 * {@link LayerConfig}: config/layers.json by default. Every attribute is set explicitly (an
 * allowlist), and most are dropped below the zoom where a style would use them, to keep
 * low-zoom tiles small and let features merge.
 */
public class BaseMapProfile implements Profile {

  static final String WATER_POLYGONS = "water_polygons";
  static final String OSM = "osm";

  private static final Set<String> TRANSIT_ROUTES = Set.of("subway", "light_rail", "tram", "train", "monorail");
  private static final Pattern US_STATE_NETWORK = Pattern.compile("^US:[A-Z]{2}$");
  private static final Pattern HEX_COLOUR = Pattern.compile("^#?([0-9a-fA-F]{6}|[0-9a-fA-F]{3})$");
  private static final Pattern DIGITS = Pattern.compile("(\\d+)");

  private final LayerConfig config;
  private final int maxZoom;
  private final TagMatcher<String> landcover;
  private final TagMatcher<String> landuse;
  private final TagMatcher<String> transportation;

  /** Route relation (road or transit) that ways can belong to. */
  public record RouteRelation(long id, String route, String network, String ref, String name, String colour)
    implements OsmRelationInfo {}

  /**
   * Maps key=value tags to a class. A feature gets the class of the first matching tag,
   * checking keys in the order they first appear in the config.
   */
  static final class TagMatcher<T> {
    private final Map<String, Map<String, T>> byKey = new LinkedHashMap<>();

    void add(String keyValue, T value) {
      String[] kv = keyValue.split("=", 2);
      byKey.computeIfAbsent(kv[0], k -> new LinkedHashMap<>()).putIfAbsent(kv[1], value);
    }

    /** The match, and the key=value pair that matched it. */
    record Match<T>(T value, String key, String tagValue) {}

    Match<T> match(SourceFeature sf) {
      for (var e : byKey.entrySet()) {
        Object raw = sf.getTag(e.getKey());
        if (raw != null) {
          T value = e.getValue().get(raw.toString());
          if (value != null) {
            return new Match<>(value, e.getKey(), raw.toString());
          }
        }
      }
      return null;
    }
  }

  public BaseMapProfile() {
    this(LayerConfig.defaults());
  }

  public BaseMapProfile(LayerConfig config) {
    this.config = config;
    this.maxZoom = config.maxzoom();
    this.landcover = areaMatcher(config.layers().landcover());
    this.landuse = areaMatcher(config.layers().landuse());
    this.transportation = new TagMatcher<>();
    config.layers().transportation().classes().forEach((cls, c) -> c.match().forEach(tag -> transportation.add(tag, cls)));
  }

  private static TagMatcher<String> areaMatcher(LayerConfig.AreaLayer layer) {
    TagMatcher<String> m = new TagMatcher<>();
    layer.classes().forEach((cls, tags) -> tags.forEach(tag -> m.add(tag, cls)));
    return m;
  }

  @Override
  public List<OsmRelationInfo> preprocessOsmRelation(OsmElement.Relation relation) {
    if (!relation.hasTag("type", "route")) {
      return null;
    }
    String route = relation.getString("route");
    // Set.of(...).contains(null) throws, and some route relations have no route tag.
    if (route == null || (!"road".equals(route) && !TRANSIT_ROUTES.contains(route))) {
      return null;
    }
    return List.of(new RouteRelation(
      relation.id(),
      route,
      relation.getString("network"),
      relation.getString("ref"),
      relation.getString("name"),
      normalizeColour(relation.getString("colour"))
    ));
  }

  @Override
  public void processFeature(SourceFeature sf, FeatureCollector features) {
    var layers = config.layers();
    if (WATER_POLYGONS.equals(sf.getSource())) {
      if (sf.canBePolygon() && layers.water().enabled()) {
        features.polygon("water").setAttr("class", "ocean")
          .setMinPixelSize(layers.water().minPixelSize())
          .setZoomRange(layers.water().oceanMinzoom(), maxZoom)
          .setPixelToleranceBelowZoom(maxZoom - 1, config.simplify().polygonTolerance());
      }
      return;
    }
    if (sf.canBePolygon()) {
      processArea(sf, features);
    }
    if (sf.canBeLine() && !sf.canBePolygon()) {
      processLine(sf, features);
    } else if (sf.canBeLine() && sf.hasTag("highway") && !sf.hasTag("area", "yes")) {
      // Closed highway ways (roundabouts, loops) are still lines unless tagged area=yes.
      processLine(sf, features);
    }
    if (sf.isPoint()) {
      processPoint(sf, features);
    }
  }

  private void processArea(SourceFeature sf, FeatureCollector features) {
    var layers = config.layers();
    double polygonTolerance = config.simplify().polygonTolerance();
    String water = waterClass(sf);
    if (water != null) {
      if (layers.water().enabled()) {
        var w = layers.water();
        features.polygon("water")
          .setAttr("class", water)
          .setAttr("name", gate(w.attributes().get("name"), sf.getString("name")))
          .setMinZoom(w.minzoom())
          .setMinPixelSize(w.minPixelSize())
          .setPixelToleranceBelowZoom(maxZoom - 1, polygonTolerance);
      }
      return;
    }
    var cover = layers.landcover().enabled() ? landcover.match(sf) : null;
    if (cover != null) {
      features.polygon("landcover")
        .setAttr("class", cover.value())
        .setMinZoom(layers.landcover().minzoom())
        .setMinPixelSize(layers.landcover().minPixelSize())
        .setPixelToleranceBelowZoom(maxZoom - 1, polygonTolerance);
      return;
    }
    var use = layers.landuse().enabled() ? landuse.match(sf) : null;
    if (use != null) {
      features.polygon("landuse")
        .setAttr("class", use.value())
        .setMinZoom(layers.landuse().minzoom())
        .setMinPixelSize(layers.landuse().minPixelSize())
        .setPixelToleranceBelowZoom(maxZoom - 1, polygonTolerance);
    }
    if (layers.building().enabled() && sf.hasTag("building") && !sf.hasTag("building", "no")) {
      var b = layers.building();
      var attrs = b.attributes();
      features.polygon("building")
        .setAttr("height", gate(attrs.get("height"), parseNumber(sf.getString("height"))))
        .setAttr("min_height", gate(attrs.get("min_height"), parseNumber(sf.getString("min_height"))))
        .setAttr("levels", gate(attrs.get("levels"), parseNumber(sf.getString("building:levels"))))
        .setMinZoom(b.minzoom())
        .setMinPixelSize(b.minPixelSize())
        .setMinPixelSizeBelowZoom(maxZoom - 1, b.minPixelSizeBelowMaxzoom())
        .setPixelToleranceBelowZoom(maxZoom - 1, polygonTolerance);
    }
    var place = placeClass(sf);
    if (place != null) {
      // The innermost point (pole of inaccessibility) stays inside concave shapes, where a
      // centroid can fall outside the area it labels.
      placeLabel(features.innermostPoint("place"), sf, place);
    }
  }

  private void processLine(SourceFeature sf, FeatureCollector features) {
    var layers = config.layers();
    var t = layers.transportation();
    var match = t.enabled() ? transportation.match(sf) : null;
    if (match != null) {
      String cls = match.value();
      var c = t.classes().get(cls);
      var attrs = t.attributes();
      Integer nameZoom = c.nameMinzoom() == null ? null : Math.max(c.minzoom(), c.nameMinzoom());
      boolean rawSubclass = match.key().equals("highway") || match.key().equals("railway");
      var feature = features.line("transportation")
        .setAttr("class", cls)
        .setAttr("subclass", gate(attrs.get("subclass"), rawSubclass ? match.tagValue() : null))
        .setAttr("name", gate(nameZoom, sf.getString("name")))
        .setAttr("name_en", gate(nameZoom, sf.getString("name:en")))
        .setAttr("oneway", gate(attrs.get("oneway"), sf.hasTag("oneway", "yes", "1") ? 1 : null))
        .setAttr("brunnel", gate(attrs.get("brunnel"), brunnel(sf)))
        .setAttr("layer", gate(attrs.get("layer"), parseInteger(sf.getString("layer"))))
        .setSortKey(roadSortKey(c.sort(), sf.getString("layer")))
        .setMinZoom(c.minzoom())
        .setMinPixelSize(0)
        .setPixelToleranceBelowZoom(maxZoom - 1, config.simplify().lineTolerance());
      if (c.hasShields()) {
        addShields(feature, sf, t.maxShields());
      }
      if (c.hasTransit()) {
        addTransitLines(feature, sf, t.maxTransitRefs(), attrs.get("transit_refs"), attrs.get("transit_colours"));
      }
      return;
    }
    var ww = layers.waterway();
    String waterway = sf.getString("waterway");
    if (ww.enabled() && waterway != null && ww.classes().containsKey(waterway)) {
      features.line("waterway")
        .setAttr("class", waterway)
        .setAttr("name", gate(ww.attributes().get("name"), sf.getString("name")))
        .setMinZoom(ww.classes().get(waterway))
        .setPixelToleranceBelowZoom(maxZoom - 1, config.simplify().lineTolerance());
    }
  }

  private void processPoint(SourceFeature sf, FeatureCollector features) {
    var place = placeClass(sf);
    if (place != null) {
      placeLabel(features.point("place"), sf, place);
    }
  }

  private String placeClass(SourceFeature sf) {
    var p = config.layers().place();
    String place = sf.getString("place");
    return p.enabled() && place != null && p.classes().containsKey(place) && sf.hasTag("name") ? place : null;
  }

  private void placeLabel(FeatureCollector.Feature feature, SourceFeature sf, String place) {
    var p = config.layers().place();
    var c = p.classes().get(place);
    var grid = p.labelGrid();
    Double population = parseNumber(sf.getString("population"));
    feature
      .setAttr("class", place)
      .setAttr("name", sf.getString("name"))
      .setAttr("name_en", gate(p.attributes().get("name_en"), sf.getString("name:en")))
      .setAttr("population", gate(p.attributes().get("population"), population == null ? null : population.longValue()))
      // Higher rank sorts first, so it survives the label grid and draws first.
      .setSortKeyDescending(placeRank(c.rank(), population))
      .setPointLabelGridSizeAndLimit(grid.maxzoom(), grid.size(), grid.limit())
      .setBufferPixels(p.bufferPixels())
      .setMinZoom(c.minzoom());
  }

  /** route_N_network / route_N_ref from road route relations, else from the way's own ref. */
  static void addShields(FeatureCollector.Feature feature, SourceFeature sf, int maxShields) {
    Map<String, RouteRelation> unique = new LinkedHashMap<>();
    for (OsmReader.RelationMember<RouteRelation> member : sf.relationInfo(RouteRelation.class)) {
      RouteRelation r = member.relation();
      if ("road".equals(r.route()) && r.ref() != null && !r.ref().isBlank()) {
        unique.putIfAbsent(r.network() + "|" + r.ref(), r);
      }
    }
    List<String[]> shields = new ArrayList<>();
    if (!unique.isEmpty()) {
      unique.values().stream()
        .sorted(Comparator.comparingInt((RouteRelation r) -> networkRank(r.network()))
          .thenComparingInt(r -> leadingNumber(r.ref()))
          .thenComparing(RouteRelation::ref))
        .limit(maxShields)
        .forEach(r -> shields.add(new String[]{r.network(), r.ref().trim()}));
    } else {
      String ref = sf.getString("ref");
      if (ref != null) {
        for (String part : ref.split(";")) {
          if (!part.isBlank() && shields.size() < maxShields) {
            shields.add(new String[]{null, part.trim()});
          }
        }
      }
    }
    for (int i = 0; i < shields.size(); i++) {
      feature.setAttr("route_" + (i + 1) + "_network", shields.get(i)[0]);
      feature.setAttr("route_" + (i + 1) + "_ref", shields.get(i)[1]);
    }
  }

  /** transit_refs ("A;C;E") and transit_colours ("#0039A6;#FF6319") from transit route relations. */
  static void addTransitLines(FeatureCollector.Feature feature, SourceFeature sf, int maxRefs,
    Integer refsZoom, Integer coloursZoom) {
    TreeMap<String, String> refToColour = new TreeMap<>(Comparator
      .comparingInt(BaseMapProfile::leadingNumber).thenComparing(Comparator.naturalOrder()));
    for (OsmReader.RelationMember<RouteRelation> member : sf.relationInfo(RouteRelation.class)) {
      RouteRelation r = member.relation();
      if (!TRANSIT_ROUTES.contains(r.route())) {
        continue;
      }
      String label = r.ref() != null && !r.ref().isBlank() ? r.ref().trim() : r.name();
      if (label != null) {
        refToColour.putIfAbsent(label, r.colour());
      }
    }
    if (refToColour.isEmpty()) {
      return;
    }
    List<String> refs = refToColour.keySet().stream().limit(maxRefs).toList();
    Set<String> colours = new LinkedHashSet<>();
    for (String ref : refs) {
      String colour = refToColour.get(ref);
      if (colour != null) {
        colours.add(colour);
      }
    }
    feature.setAttr("transit_refs", gate(refsZoom, refs.isEmpty() ? null : String.join(";", refs)));
    feature.setAttr("transit_colours", gate(coloursZoom, colours.isEmpty() ? null : String.join(";", colours)));
  }

  @Override
  public List<VectorTile.Feature> postProcessLayerFeatures(String layer, int zoom,
    List<VectorTile.Feature> items) throws GeometryException {
    if (zoom >= maxZoom) {
      return items;
    }
    return switch (layer) {
      case "transportation", "waterway" ->
        FeatureMerge.mergeLineStrings(items, 0.5, config.simplify().lineTolerance(), 4);
      case "water", "landcover", "landuse" -> FeatureMerge.mergeOverlappingPolygons(items, 1);
      default -> items;
    };
  }

  /**
   * Emits value only from zoom minZoom up. A null minZoom means never; null values are
   * always omitted (an attribute is never set to an empty value).
   */
  static Object gate(Integer minZoom, Object value) {
    if (value == null || minZoom == null) {
      return null;
    }
    return minZoom <= 0 ? value : ZoomFunction.minZoom(minZoom, value);
  }

  static String waterClass(SourceFeature sf) {
    if (sf.hasTag("natural", "water")) {
      String water = sf.getString("water");
      if (water == null) {
        return "lake";
      }
      return switch (water) {
        case "river", "canal", "stream" -> "river";
        case "reservoir", "basin", "pond" -> water;
        default -> "lake";
      };
    }
    if (sf.hasTag("waterway", "riverbank", "dock", "canal")) {
      return "river";
    }
    if (sf.hasTag("landuse", "reservoir", "basin")) {
      return sf.getString("landuse");
    }
    return null;
  }

  /** Draw order within the transportation layer: by layer, then by class sort (paths 0 ... motorways 7). */
  static int roadSortKey(int classSort, String layer) {
    Double l = parseNumber(layer);
    int layerOffset = l == null || l.isNaN() ? 0 : (int) Math.max(-5, Math.min(5, l));
    return layerOffset * 10 + classSort;
  }

  /** Label priority: class rank first, then population (log scale). Higher is more important. */
  static int placeRank(int classRank, Double population) {
    int populationScore = population == null || population < 1 ? 0
      : (int) Math.min(999, Math.round(Math.log10(population) * 100));
    return classRank * 1000 + populationScore;
  }

  /** Lower is more important: Interstate, US route, state route, other national/regional networks. */
  static int networkRank(String network) {
    if (network == null) {
      return 9;
    }
    if (network.equals("US:I")) {
      return 0;
    }
    if (network.startsWith("US:I:")) {
      return 1;
    }
    if (network.equals("US:US")) {
      return 2;
    }
    if (network.startsWith("US:US:")) {
      return 3;
    }
    if (US_STATE_NETWORK.matcher(network).matches()) {
      return 4;
    }
    if (network.startsWith("US:")) {
      return 5;
    }
    return 6;
  }

  static int leadingNumber(String ref) {
    if (ref == null) {
      return Integer.MAX_VALUE;
    }
    var m = DIGITS.matcher(ref);
    if (m.find()) {
      try {
        return Integer.parseInt(m.group(1));
      } catch (NumberFormatException e) {
        return Integer.MAX_VALUE;
      }
    }
    return Integer.MAX_VALUE;
  }

  static String normalizeColour(String colour) {
    if (colour == null || !HEX_COLOUR.matcher(colour.trim()).matches()) {
      return null; // named colours ("blue") are left to the style
    }
    String hex = colour.trim().replace("#", "").toUpperCase(Locale.ROOT);
    if (hex.length() == 3) {
      hex = "" + hex.charAt(0) + hex.charAt(0) + hex.charAt(1) + hex.charAt(1) + hex.charAt(2) + hex.charAt(2);
    }
    return "#" + hex;
  }

  static String brunnel(SourceFeature sf) {
    if (sf.hasTag("bridge") && !sf.hasTag("bridge", "no")) {
      return "bridge";
    }
    if (sf.hasTag("tunnel") && !sf.hasTag("tunnel", "no")) {
      return "tunnel";
    }
    return null;
  }

  static Integer parseInteger(String value) {
    Double d = parseNumber(value);
    return d == null || d.isNaN() ? null : (int) Math.round(d);
  }

  static Double parseNumber(String value) {
    if (value == null) {
      return null;
    }
    try {
      return Double.parseDouble(value.replaceAll("[^0-9.\\-]", ""));
    } catch (NumberFormatException e) {
      return null;
    }
  }

  @Override
  public String name() {
    return "wireless-maps-osm";
  }

  @Override
  public String description() {
    return "City base map from OpenStreetMap, without POIs";
  }

  @Override
  public String attribution() {
    return "<a href=\"https://www.openstreetmap.org/copyright\" target=\"_blank\">&copy; OpenStreetMap contributors</a>";
  }

  @Override
  public String version() {
    return BaseMapProfile.class.getPackage().getImplementationVersion();
  }

  @Override
  public boolean isOverlay() {
    return false;
  }

  /**
   * Usage: java -jar wireless-maps-osm-tiles.jar --osm_path=city.osm.pbf --output=base.pmtiles
   * [--bounds=w,s,e,n] [--layer_config=layers.json] [--water_polygons_path=water-polygons-split-3857.zip]
   *
   * <p>With --validate_only=true it only checks the layer config: it prints
   * {"ok":true} or {"ok":false,"problems":[...]} and exits 0 or 2.
   */
  public static void main(String[] args) throws Exception {
    Arguments arguments = Arguments.fromArgsOrConfigFile(args);
    String configPath = arguments.getString("layer_config", "layer config JSON (default: bundled config/layers.json)", "");
    if (arguments.getBoolean("validate_only", "only validate the layer config", false)) {
      System.exit(validate(configPath));
    }
    if (arguments.getBoolean("worker", "run builds from JSON requests on stdin in one JVM (see Worker)", false)) {
      Worker.run();
      return;
    }
    build(arguments);
  }

  /** One build: the same for the command line and for each request to the {@link Worker}. */
  static void build(Arguments arguments) throws Exception {
    String configPath = arguments.getString("layer_config", "layer config JSON (default: bundled config/layers.json)", "");
    LayerConfig config = configPath.isBlank() ? LayerConfig.defaults() : LayerConfig.load(Path.of(configPath));
    // The config's maxzoom is the default; an explicit --maxzoom (e.g. a quick preview) wins.
    arguments = arguments.withDefault("maxzoom", config.maxzoom());

    Path osm = arguments.inputFile("osm_path", "OSM .osm.pbf extract", Path.of("data", "input.osm.pbf"));
    Path output = Path.of(arguments.getString("output", "output .pmtiles path", "base.pmtiles"));
    String water = arguments.getString("water_polygons_path",
      "optional OSM water polygons shapefile zip (EPSG:3857) for coastlines", "");

    Planetiler planetiler = Planetiler.create(arguments)
      .setProfile(new BaseMapProfile(config))
      .addOsmSource(OSM, osm);
    if (!water.isBlank()) {
      planetiler.addShapefileSource("EPSG:3857", WATER_POLYGONS, Path.of(water));
    }
    planetiler.overwriteOutput(output).run();
  }

  private static int validate(String configPath) {
    List<String> problems = problems(configPath);
    StringBuilder json = new StringBuilder("{\"ok\":").append(problems.isEmpty()).append(",\"problems\":[");
    for (int i = 0; i < problems.size(); i++) {
      json.append(i == 0 ? "" : ",").append('"')
        .append(problems.get(i).replace("\\", "\\\\").replace("\"", "\\\"").replace("\n", "\\n")).append('"');
    }
    System.out.println(json.append("]}"));
    return problems.isEmpty() ? 0 : 2;
  }

  /** Problems in a layer config (empty when valid); a blank path means the bundled default. */
  static List<String> problems(String configPath) {
    List<String> problems;
    try {
      if (configPath.isBlank()) {
        LayerConfig.defaults();
      } else {
        LayerConfig.load(Path.of(configPath));
      }
      problems = List.of();
    } catch (LayerConfig.InvalidConfigException e) {
      problems = e.problems();
    } catch (RuntimeException e) {
      problems = List.of(String.valueOf(e.getMessage()));
    }
    return problems;
  }
}
