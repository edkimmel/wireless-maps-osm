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
 * <p>Every attribute is set explicitly (an allowlist), and most are dropped below the zoom
 * where a style would use them, to keep low-zoom tiles small and let features merge.
 */
public class BaseMapProfile implements Profile {

  static final String WATER_POLYGONS = "water_polygons";
  static final String OSM = "osm";
  static final int MAX_ZOOM = 14;

  /** Simplification tolerance (tile pixels) used below the max zoom, per layer. */
  static final double POLYGON_TOLERANCE = 0.5;
  static final double LINE_TOLERANCE = 0.25;

  /** Place labels: at zoom <= this, keep at most LABEL_GRID_LIMIT per LABEL_GRID_PX cell. */
  static final int LABEL_GRID_MAX_ZOOM = 13;
  static final double LABEL_GRID_PX = 128;
  static final int LABEL_GRID_LIMIT = 3;

  /** Most road shields emitted per way (route_1_* .. route_3_*). */
  static final int MAX_SHIELDS = 3;
  /** Most transit line refs joined into transit_refs. */
  static final int MAX_TRANSIT_REFS = 8;

  private static final Map<String, String> LANDCOVER = Map.ofEntries(
    Map.entry("leisure=park", "park"),
    Map.entry("leisure=garden", "park"),
    Map.entry("leisure=playground", "park"),
    Map.entry("leisure=pitch", "pitch"),
    Map.entry("leisure=golf_course", "grass"),
    Map.entry("landuse=grass", "grass"),
    Map.entry("landuse=meadow", "grass"),
    Map.entry("landuse=recreation_ground", "park"),
    Map.entry("landuse=village_green", "park"),
    Map.entry("landuse=forest", "wood"),
    Map.entry("natural=wood", "wood"),
    Map.entry("natural=scrub", "wood"),
    Map.entry("landuse=cemetery", "cemetery"),
    Map.entry("natural=beach", "sand"),
    Map.entry("natural=sand", "sand"),
    Map.entry("natural=wetland", "wetland")
  );

  private static final Set<String> LANDUSE = Set.of(
    "residential", "commercial", "retail", "industrial", "railway", "construction", "education"
  );

  private static final Set<String> PLACES = Set.of(
    "city", "town", "village", "hamlet", "suburb", "quarter", "neighbourhood", "island"
  );

  private static final Set<String> RAIL_CLASSES = Set.of("rail", "subway", "light_rail", "tram", "monorail");
  private static final Set<String> TRANSIT_ROUTES = Set.of("subway", "light_rail", "tram", "train", "monorail");
  private static final Pattern US_STATE_NETWORK = Pattern.compile("^US:[A-Z]{2}$");
  private static final Pattern HEX_COLOUR = Pattern.compile("^#?([0-9a-fA-F]{6}|[0-9a-fA-F]{3})$");

  /** Route relation (road or transit) that ways can belong to. */
  public record RouteRelation(long id, String route, String network, String ref, String name, String colour)
    implements OsmRelationInfo {}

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
    if (WATER_POLYGONS.equals(sf.getSource())) {
      if (sf.canBePolygon()) {
        features.polygon("water").setAttr("class", "ocean").setMinPixelSize(2).setZoomRange(0, MAX_ZOOM)
          .setPixelToleranceBelowZoom(MAX_ZOOM - 1, POLYGON_TOLERANCE);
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
    String water = waterClass(sf);
    if (water != null) {
      features.polygon("water")
        .setAttr("class", water)
        .setAttr("name", fromZoom(12, sf.getString("name")))
        .setMinZoom(6)
        .setMinPixelSize(2)
        .setPixelToleranceBelowZoom(MAX_ZOOM - 1, POLYGON_TOLERANCE);
      return;
    }
    for (var entry : LANDCOVER.entrySet()) {
      String[] kv = entry.getKey().split("=", 2);
      if (sf.hasTag(kv[0], kv[1])) {
        features.polygon("landcover")
          .setAttr("class", entry.getValue())
          .setMinZoom(10)
          .setMinPixelSize(2)
          .setPixelToleranceBelowZoom(MAX_ZOOM - 1, POLYGON_TOLERANCE);
        return;
      }
    }
    String landuse = sf.getString("landuse");
    if (landuse != null && LANDUSE.contains(landuse)) {
      features.polygon("landuse")
        .setAttr("class", landuse)
        .setMinZoom(11)
        .setMinPixelSize(2)
        .setPixelToleranceBelowZoom(MAX_ZOOM - 1, POLYGON_TOLERANCE);
    }
    if (sf.hasTag("building") && !sf.hasTag("building", "no")) {
      // Heights only matter for 3D extrusion at the max zoom (which the client overzooms).
      features.polygon("building")
        .setAttr("height", fromZoom(MAX_ZOOM, parseNumber(sf.getString("height"))))
        .setAttr("min_height", fromZoom(MAX_ZOOM, parseNumber(sf.getString("min_height"))))
        .setAttr("levels", fromZoom(MAX_ZOOM, parseNumber(sf.getString("building:levels"))))
        .setMinZoom(13)
        .setMinPixelSize(1)
        .setMinPixelSizeBelowZoom(MAX_ZOOM - 1, 4)
        .setPixelToleranceBelowZoom(MAX_ZOOM - 1, POLYGON_TOLERANCE);
    }
    String place = sf.getString("place");
    if (place != null && PLACES.contains(place) && sf.hasTag("name")) {
      // The innermost point (pole of inaccessibility) stays inside concave shapes, where a
      // centroid can fall outside the area it labels.
      placeLabel(features.innermostPoint("place"), sf, place);
    }
  }

  private void processLine(SourceFeature sf, FeatureCollector features) {
    String highway = sf.getString("highway");
    String railway = sf.getString("railway");
    String cls = null;
    int minZoom = MAX_ZOOM;
    if (highway != null) {
      cls = highwayClass(highway);
      minZoom = highwayMinZoom(cls);
    } else if (railway != null && RAIL_CLASSES.contains(railway)) {
      cls = railway;
      minZoom = "rail".equals(railway) ? 9 : 12;
    } else if (sf.hasTag("route", "ferry")) {
      cls = "ferry";
      minZoom = 10;
    }
    if (cls != null) {
      int labelZoom = Math.max(minZoom, nameMinZoom(cls));
      var feature = features.line("transportation")
        .setAttr("class", cls)
        .setAttr("subclass", fromZoom(13, highway != null ? highway : railway))
        .setAttr("name", fromZoom(labelZoom, sf.getString("name")))
        .setAttr("name_en", fromZoom(labelZoom, sf.getString("name:en")))
        .setAttr("oneway", fromZoom(MAX_ZOOM, sf.hasTag("oneway", "yes", "1") ? 1 : null))
        .setAttr("brunnel", fromZoom(12, brunnel(sf)))
        .setAttr("layer", fromZoom(12, parseInteger(sf.getString("layer"))))
        .setSortKey(roadSortKey(cls, sf.getString("layer")))
        .setMinZoom(minZoom)
        .setMinPixelSize(0)
        .setPixelToleranceBelowZoom(MAX_ZOOM - 1, LINE_TOLERANCE);
      if (highway != null) {
        addShields(feature, sf);
      } else if (RAIL_CLASSES.contains(cls)) {
        addTransitLines(feature, sf);
      }
      return;
    }
    String waterway = sf.getString("waterway");
    if (waterway != null && Set.of("river", "canal", "stream", "drain", "ditch").contains(waterway)) {
      features.line("waterway")
        .setAttr("class", waterway)
        .setAttr("name", fromZoom(13, sf.getString("name")))
        .setMinZoom(Set.of("river", "canal").contains(waterway) ? 8 : 13)
        .setPixelToleranceBelowZoom(MAX_ZOOM - 1, LINE_TOLERANCE);
    }
  }

  private void processPoint(SourceFeature sf, FeatureCollector features) {
    String place = sf.getString("place");
    if (place != null && PLACES.contains(place) && sf.hasTag("name")) {
      placeLabel(features.point("place"), sf, place);
    }
  }

  private static void placeLabel(FeatureCollector.Feature feature, SourceFeature sf, String place) {
    Double population = parseNumber(sf.getString("population"));
    feature
      .setAttr("class", place)
      .setAttr("name", sf.getString("name"))
      .setAttr("name_en", sf.getString("name:en"))
      .setAttr("population", population == null ? null : population.longValue())
      // Higher rank sorts first, so it survives the label grid and draws first.
      .setSortKeyDescending(placeRank(place, population))
      .setPointLabelGridSizeAndLimit(LABEL_GRID_MAX_ZOOM, LABEL_GRID_PX, LABEL_GRID_LIMIT)
      .setBufferPixels(64)
      .setMinZoom(placeMinZoom(place));
  }

  /** route_N_network / route_N_ref from road route relations, else from the way's own ref. */
  static void addShields(FeatureCollector.Feature feature, SourceFeature sf) {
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
        .limit(MAX_SHIELDS)
        .forEach(r -> shields.add(new String[]{r.network(), r.ref().trim()}));
    } else {
      String ref = sf.getString("ref");
      if (ref != null) {
        for (String part : ref.split(";")) {
          if (!part.isBlank() && shields.size() < MAX_SHIELDS) {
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
  static void addTransitLines(FeatureCollector.Feature feature, SourceFeature sf) {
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
    List<String> refs = refToColour.keySet().stream().limit(MAX_TRANSIT_REFS).toList();
    Set<String> colours = new LinkedHashSet<>();
    for (String ref : refs) {
      String colour = refToColour.get(ref);
      if (colour != null) {
        colours.add(colour);
      }
    }
    feature.setAttr("transit_refs", fromZoom(12, String.join(";", refs)));
    feature.setAttr("transit_colours", fromZoom(12, colours.isEmpty() ? null : String.join(";", colours)));
  }

  @Override
  public List<VectorTile.Feature> postProcessLayerFeatures(String layer, int zoom,
    List<VectorTile.Feature> items) throws GeometryException {
    if (zoom >= MAX_ZOOM) {
      return items;
    }
    return switch (layer) {
      case "transportation", "waterway" -> FeatureMerge.mergeLineStrings(items, 0.5, LINE_TOLERANCE, 4);
      case "water", "landcover", "landuse" -> FeatureMerge.mergeOverlappingPolygons(items, 1);
      default -> items;
    };
  }

  /** Wraps a value so it is only emitted at zoom >= minZoom. Null stays null (attribute omitted). */
  static Object fromZoom(int minZoom, Object value) {
    return value == null ? null : ZoomFunction.minZoom(minZoom, value);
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

  static String highwayClass(String highway) {
    return switch (highway) {
      case "motorway", "motorway_link" -> "motorway";
      case "trunk", "trunk_link" -> "trunk";
      case "primary", "primary_link" -> "primary";
      case "secondary", "secondary_link" -> "secondary";
      case "tertiary", "tertiary_link" -> "tertiary";
      case "residential", "unclassified", "living_street", "road" -> "minor";
      case "service" -> "service";
      case "pedestrian", "footway", "path", "cycleway", "steps", "track", "bridleway" -> "path";
      default -> null;
    };
  }

  static int highwayMinZoom(String cls) {
    if (cls == null) {
      return MAX_ZOOM;
    }
    return switch (cls) {
      case "motorway", "trunk" -> 5;
      case "primary" -> 8;
      case "secondary" -> 9;
      case "tertiary" -> 11;
      case "minor" -> 12;
      case "service" -> 13;
      default -> MAX_ZOOM;
    };
  }

  /** First zoom at which a line's name is emitted. */
  static int nameMinZoom(String cls) {
    return switch (cls) {
      case "motorway", "trunk", "primary" -> 10;
      case "secondary", "tertiary", "rail", "subway", "light_rail", "tram", "monorail", "ferry" -> 12;
      case "minor" -> 13;
      default -> MAX_ZOOM;
    };
  }

  /** Draw order within the transportation layer: minor roads first, then bigger roads, bridges on top. */
  static int roadSortKey(String cls, String layer) {
    int rank = switch (cls) {
      case "path" -> 0;
      case "service" -> 1;
      case "minor" -> 2;
      case "tertiary" -> 3;
      case "secondary" -> 4;
      case "primary" -> 5;
      case "trunk" -> 6;
      case "motorway" -> 7;
      default -> 8; // rail, transit, ferry
    };
    Double l = parseNumber(layer);
    int layerOffset = l == null ? 0 : (int) Math.max(-5, Math.min(5, l));
    return layerOffset * 10 + rank;
  }

  static int placeMinZoom(String place) {
    return switch (place) {
      case "city" -> 4;
      case "town" -> 7;
      case "village", "island" -> 10;
      case "suburb" -> 11;
      case "quarter", "neighbourhood", "hamlet" -> 13;
      default -> MAX_ZOOM;
    };
  }

  /** Label priority: place class first, then population (log scale). Higher is more important. */
  static int placeRank(String place, Double population) {
    int classWeight = switch (place) {
      case "city" -> 7;
      case "town" -> 6;
      case "suburb" -> 5;
      case "village", "quarter" -> 4;
      case "island", "neighbourhood" -> 3;
      default -> 2;
    };
    int populationScore = population == null || population < 1 ? 0
      : (int) Math.min(999, Math.round(Math.log10(population) * 100));
    return classWeight * 1000 + populationScore;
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
    var m = Pattern.compile("(\\d+)").matcher(ref);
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
   * [--bounds=w,s,e,n] [--water_polygons_path=water-polygons-split-3857.zip]
   */
  public static void main(String[] args) throws Exception {
    Arguments arguments = Arguments.fromArgsOrConfigFile(args);
    Path osm = arguments.inputFile("osm_path", "OSM .osm.pbf extract", Path.of("data", "input.osm.pbf"));
    Path output = Path.of(arguments.getString("output", "output .pmtiles path", "base.pmtiles"));
    String water = arguments.getString("water_polygons_path",
      "optional OSM water polygons shapefile zip (EPSG:3857) for coastlines", "");

    Planetiler planetiler = Planetiler.create(arguments)
      .setProfile(new BaseMapProfile())
      .addOsmSource(OSM, osm);
    if (!water.isBlank()) {
      planetiler.addShapefileSource("EPSG:3857", WATER_POLYGONS, Path.of(water));
    }
    planetiler.overwriteOutput(output).run();
  }
}
