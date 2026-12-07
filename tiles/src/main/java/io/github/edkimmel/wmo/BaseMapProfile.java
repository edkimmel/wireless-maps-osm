package io.github.edkimmel.wmo;

import com.onthegomap.planetiler.FeatureCollector;
import com.onthegomap.planetiler.FeatureMerge;
import com.onthegomap.planetiler.Planetiler;
import com.onthegomap.planetiler.Profile;
import com.onthegomap.planetiler.VectorTile;
import com.onthegomap.planetiler.config.Arguments;
import com.onthegomap.planetiler.geo.GeometryException;
import com.onthegomap.planetiler.reader.SourceFeature;
import java.nio.file.Path;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Base map profile for wireless-maps-osm.
 *
 * <p>Builds a city base map from OpenStreetMap only. The schema (documented in SCHEMA.md) is
 * deliberately free of points of interest: POIs are drawn by the app's own dynamic layer, so
 * this profile emits place names, streets, water, land cover and buildings, and nothing else.
 */
public class BaseMapProfile implements Profile {

  static final String WATER_POLYGONS = "water_polygons";
  static final String OSM = "osm";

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

  @Override
  public void processFeature(SourceFeature sf, FeatureCollector features) {
    if (WATER_POLYGONS.equals(sf.getSource())) {
      if (sf.canBePolygon()) {
        features.polygon("water").setAttr("class", "ocean").setMinPixelSize(2).setZoomRange(0, 14);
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
        .setAttr("name", sf.getString("name"))
        .setMinZoom(6)
        .setMinPixelSize(2);
      return;
    }
    for (var entry : LANDCOVER.entrySet()) {
      String[] kv = entry.getKey().split("=", 2);
      if (sf.hasTag(kv[0], kv[1])) {
        features.polygon("landcover")
          .setAttr("class", entry.getValue())
          .setMinZoom(10)
          .setMinPixelSize(2);
        return;
      }
    }
    String landuse = sf.getString("landuse");
    if (landuse != null && LANDUSE.contains(landuse)) {
      features.polygon("landuse").setAttr("class", landuse).setMinZoom(11).setMinPixelSize(2);
    }
    if (sf.hasTag("building") && !sf.hasTag("building", "no")) {
      features.polygon("building")
        .setAttr("height", parseNumber(sf.getString("height")))
        .setAttr("min_height", parseNumber(sf.getString("min_height")))
        .setAttr("levels", parseNumber(sf.getString("building:levels")))
        .setMinZoom(13)
        .setMinPixelSize(1);
    }
    String place = sf.getString("place");
    if (place != null && PLACES.contains(place) && sf.hasTag("name")) {
      features.centroid("place")
        .setAttr("class", place)
        .setAttr("name", sf.getString("name"))
        .setAttr("name_en", sf.getString("name:en"))
        .setMinZoom(placeMinZoom(place));
    }
  }

  private void processLine(SourceFeature sf, FeatureCollector features) {
    String highway = sf.getString("highway");
    String railway = sf.getString("railway");
    String cls = null;
    int minZoom = 14;
    if (highway != null) {
      cls = highwayClass(highway);
      minZoom = highwayMinZoom(cls);
    } else if (railway != null && Set.of("rail", "subway", "light_rail", "tram", "monorail").contains(railway)) {
      cls = railway;
      minZoom = "rail".equals(railway) ? 9 : 12;
    } else if (sf.hasTag("route", "ferry")) {
      cls = "ferry";
      minZoom = 10;
    }
    if (cls != null) {
      features.line("transportation")
        .setAttr("class", cls)
        .setAttr("subclass", highway != null ? highway : railway)
        .setAttr("name", sf.getString("name"))
        .setAttr("name_en", sf.getString("name:en"))
        .setAttr("ref", sf.getString("ref"))
        .setAttr("oneway", sf.hasTag("oneway", "yes", "1") ? 1 : null)
        .setAttr("brunnel", brunnel(sf))
        .setAttr("layer", parseNumber(sf.getString("layer")))
        .setMinZoom(minZoom)
        .setMinPixelSize(0);
      return;
    }
    String waterway = sf.getString("waterway");
    if (waterway != null && Set.of("river", "canal", "stream", "drain", "ditch").contains(waterway)) {
      features.line("waterway")
        .setAttr("class", waterway)
        .setAttr("name", sf.getString("name"))
        .setMinZoom(Set.of("river", "canal").contains(waterway) ? 8 : 13);
    }
  }

  private void processPoint(SourceFeature sf, FeatureCollector features) {
    String place = sf.getString("place");
    if (place != null && PLACES.contains(place) && sf.hasTag("name")) {
      features.point("place")
        .setAttr("class", place)
        .setAttr("name", sf.getString("name"))
        .setAttr("name_en", sf.getString("name:en"))
        .setAttr("population", parseNumber(sf.getString("population")))
        .setMinZoom(placeMinZoom(place));
    }
  }

  @Override
  public List<VectorTile.Feature> postProcessLayerFeatures(String layer, int zoom,
    List<VectorTile.Feature> items) throws GeometryException {
    if (zoom >= 14) {
      return items;
    }
    return switch (layer) {
      case "transportation", "waterway" -> FeatureMerge.mergeLineStrings(items, 0.5, 0.1, 4);
      case "water", "landcover", "landuse" -> FeatureMerge.mergeOverlappingPolygons(items, 1);
      default -> items;
    };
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
      return 14;
    }
    return switch (cls) {
      case "motorway", "trunk" -> 5;
      case "primary" -> 8;
      case "secondary" -> 9;
      case "tertiary" -> 11;
      case "minor" -> 12;
      case "service" -> 13;
      default -> 14;
    };
  }

  static int placeMinZoom(String place) {
    return switch (place) {
      case "city" -> 4;
      case "town" -> 7;
      case "village", "island" -> 10;
      case "suburb" -> 11;
      case "quarter", "neighbourhood", "hamlet" -> 13;
      default -> 14;
    };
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
