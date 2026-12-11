CREATE TABLE IF NOT EXISTS dim_location (
    location_key INTEGER PRIMARY KEY,
    district_id INTEGER NOT NULL UNIQUE CHECK (district_id IN (19, 20)),
    district_name VARCHAR NOT NULL,
    latitude DOUBLE NOT NULL,
    longitude DOUBLE NOT NULL,
    green_space_share_pct DOUBLE NOT NULL CHECK (green_space_share_pct BETWEEN 0 AND 100),
    green_source_name VARCHAR NOT NULL,
    green_is_demo BOOLEAN NOT NULL,
    green_is_modelled BOOLEAN NOT NULL
);

CREATE TABLE IF NOT EXISTS dim_date (
    date_key INTEGER PRIMARY KEY,
    full_date DATE NOT NULL UNIQUE,
    year INTEGER NOT NULL,
    quarter INTEGER NOT NULL,
    month INTEGER NOT NULL,
    month_name VARCHAR NOT NULL
);

CREATE TABLE IF NOT EXISTS dim_property_type (
    property_type_key INTEGER PRIMARY KEY,
    property_type VARCHAR NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS dim_condition (
    condition_key INTEGER PRIMARY KEY,
    condition VARCHAR NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS dim_air_quality_category (
    air_quality_category_key INTEGER PRIMARY KEY,
    category_code VARCHAR NOT NULL UNIQUE,
    category_label_hu VARCHAR NOT NULL,
    severity_order INTEGER NOT NULL UNIQUE,
    mapping_note VARCHAR NOT NULL
);

CREATE TABLE IF NOT EXISTS dim_station (
    station_key INTEGER PRIMARY KEY,
    station_id VARCHAR NOT NULL UNIQUE,
    station_name VARCHAR NOT NULL,
    latitude DOUBLE NOT NULL,
    longitude DOUBLE NOT NULL,
    provider VARCHAR NOT NULL
);

CREATE TABLE IF NOT EXISTS dim_pollutant (
    pollutant_key INTEGER PRIMARY KEY,
    pollutant VARCHAR NOT NULL UNIQUE,
    canonical_unit VARCHAR NOT NULL
);

CREATE TABLE IF NOT EXISTS fact_real_estate_listing (
    listing_key BIGINT PRIMARY KEY,
    listing_id VARCHAR NOT NULL UNIQUE,
    location_key INTEGER NOT NULL REFERENCES dim_location(location_key),
    date_key INTEGER NOT NULL REFERENCES dim_date(date_key),
    property_type_key INTEGER NOT NULL REFERENCES dim_property_type(property_type_key),
    condition_key INTEGER NOT NULL REFERENCES dim_condition(condition_key),
    station_key INTEGER NOT NULL REFERENCES dim_station(station_key),
    air_quality_category_key INTEGER NOT NULL
        REFERENCES dim_air_quality_category(air_quality_category_key),
    transaction_type VARCHAR NOT NULL CHECK (transaction_type IN ('sale', 'rent')),
    room_count DOUBLE NOT NULL,
    area_sqm DOUBLE NOT NULL,
    price_huf DOUBLE NOT NULL,
    price_per_sqm DOUBLE NOT NULL,
    latitude DOUBLE NOT NULL,
    longitude DOUBLE NOT NULL,
    station_distance_km DOUBLE NOT NULL,
    pm25 DOUBLE,
    pm10 DOUBLE,
    no2 DOUBLE,
    o3 DOUBLE,
    pm25_value_origin VARCHAR NOT NULL,
    pm10_value_origin VARCHAR NOT NULL,
    no2_value_origin VARCHAR NOT NULL,
    o3_value_origin VARCHAR NOT NULL,
    used_period_fallback BOOLEAN NOT NULL,
    assignment_method VARCHAR NOT NULL,
    green_space_share_pct DOUBLE NOT NULL,
    source_name VARCHAR NOT NULL,
    environment_source_name VARCHAR NOT NULL,
    green_source_name VARCHAR NOT NULL,
    property_is_demo BOOLEAN NOT NULL,
    property_is_modelled BOOLEAN NOT NULL,
    environment_is_demo BOOLEAN NOT NULL,
    environment_is_modelled BOOLEAN NOT NULL,
    green_is_demo BOOLEAN NOT NULL,
    green_is_modelled BOOLEAN NOT NULL,
    room_category VARCHAR,
    is_new_build BOOLEAN,
    floor_number DOUBLE,
    street VARCHAR,
    url VARCHAR,
    geocode_level VARCHAR,
    location_is_approximate BOOLEAN,
    pm25_station_id VARCHAR,
    pm10_station_id VARCHAR,
    no2_station_id VARCHAR,
    pm25_station_distance_km DOUBLE,
    pm10_station_distance_km DOUBLE,
    no2_station_distance_km DOUBLE,
    pm25_idw DOUBLE,
    pm10_idw DOUBLE,
    no2_idw DOUBLE,
    green_share_300m_pct DOUBLE CHECK (green_share_300m_pct IS NULL OR green_share_300m_pct BETWEEN 0 AND 100),
    green_share_500m_pct DOUBLE CHECK (green_share_500m_pct IS NULL OR green_share_500m_pct BETWEEN 0 AND 100),
    nearest_park_forest_m DOUBLE,
    loaded_at TIMESTAMP NOT NULL
);

CREATE TABLE IF NOT EXISTS fact_air_quality (
    air_quality_key BIGINT PRIMARY KEY,
    station_key INTEGER NOT NULL REFERENCES dim_station(station_key),
    date_key INTEGER NOT NULL REFERENCES dim_date(date_key),
    pollutant_key INTEGER NOT NULL REFERENCES dim_pollutant(pollutant_key),
    value DOUBLE NOT NULL,
    original_value DOUBLE NOT NULL,
    original_unit VARCHAR NOT NULL,
    canonical_unit VARCHAR NOT NULL,
    value_origin VARCHAR NOT NULL,
    aggregation VARCHAR NOT NULL,
    data_coverage_pct DOUBLE,
    is_demo BOOLEAN NOT NULL,
    is_modelled BOOLEAN NOT NULL,
    source_name VARCHAR NOT NULL,
    loaded_at TIMESTAMP NOT NULL,
    UNIQUE(station_key, date_key, pollutant_key)
);

CREATE OR REPLACE VIEW vw_property_environment AS
SELECT
    f.listing_key,
    f.listing_id,
    l.district_id,
    l.district_name,
    dt.full_date AS listed_date,
    pt.property_type,
    c.condition,
    aq.category_code AS air_quality_category,
    aq.category_label_hu AS air_quality_category_label,
    s.station_id,
    s.station_name,
    l.latitude AS district_latitude,
    l.longitude AS district_longitude,
    f.transaction_type,
    f.room_count,
    f.area_sqm,
    f.price_huf,
    f.price_per_sqm,
    f.station_distance_km,
    f.pm25,
    f.pm10,
    f.no2,
    f.o3,
    f.pm25_value_origin,
    f.pm10_value_origin,
    f.no2_value_origin,
    f.o3_value_origin,
    f.used_period_fallback,
    f.assignment_method,
    f.green_space_share_pct,
    f.source_name,
    f.environment_source_name,
    f.green_source_name,
    f.property_is_demo,
    f.property_is_modelled,
    f.environment_is_demo,
    f.environment_is_modelled,
    f.green_is_demo,
    f.green_is_modelled,
    f.room_category,
    f.is_new_build,
    f.floor_number,
    f.street,
    f.url,
    f.latitude,
    f.longitude,
    f.geocode_level,
    f.location_is_approximate,
    f.pm25_station_id,
    f.pm10_station_id,
    f.no2_station_id,
    f.pm25_station_distance_km,
    f.pm10_station_distance_km,
    f.no2_station_distance_km,
    f.pm25_idw,
    f.pm10_idw,
    f.no2_idw,
    f.green_share_300m_pct,
    f.green_share_500m_pct,
    f.nearest_park_forest_m,
    dt.year AS listed_year,
    dt.month AS listed_month
FROM fact_real_estate_listing f
JOIN dim_location l USING (location_key)
JOIN dim_date dt USING (date_key)
JOIN dim_property_type pt USING (property_type_key)
JOIN dim_condition c USING (condition_key)
JOIN dim_air_quality_category aq USING (air_quality_category_key)
JOIN dim_station s USING (station_key);

-- Régi táblanevek megtartása, hogy a korábbi lekérdezések is működjenek.
CREATE OR REPLACE VIEW dim_district AS SELECT * FROM dim_location;
CREATE OR REPLACE VIEW fact_property AS SELECT * FROM fact_real_estate_listing;
