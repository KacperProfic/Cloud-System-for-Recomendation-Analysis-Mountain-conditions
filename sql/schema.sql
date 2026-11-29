--
-- PostgreSQL database dump
--

\restrict Eq3ePZhUcpAAT8Gkm1Rh7W3t7ZUFipBDl4Hmfkugu6OnsiZyS4dwd7Cpw0iNDJ2

-- Dumped from database version 18.7
-- Dumped by pg_dump version 18.7

-- Started on 2026-11-29 06:18:27

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET transaction_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

--
-- TOC entry 6 (class 2615 OID 16390)
-- Name: dwh; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA dwh;


--
-- TOC entry 7 (class 2615 OID 16391)
-- Name: staging; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA staging;


--
-- TOC entry 256 (class 1255 OID 20854)
-- Name: refresh_dynamic_facts(); Type: PROCEDURE; Schema: dwh; Owner: -
--

CREATE PROCEDURE dwh.refresh_dynamic_facts()
    LANGUAGE plpgsql
    AS $$
BEGIN
    RAISE NOTICE '1. Ładowanie prognozy pogody do dwh.fact_weather...';
    WITH latest_weather AS (
        SELECT DISTINCT ON (location_id_requested)
            location_id_requested AS location_id,
            api_payload::jsonb AS payload
        FROM staging.raw_weather
        WHERE (api_payload::jsonb ->> 'is_forecast')::boolean IS TRUE
        ORDER BY location_id_requested, inserted_at DESC
    ),
    unpacked AS (
        SELECT
            lw.location_id,
            TO_CHAR((elem.dt)::date, 'YYYYMMDD')::int AS time_id,
            (lw.payload->'daily'->'temperature_2m_max'->>(elem.idx - 1)::int)::numeric AS temperature_c,
            (lw.payload->'daily'->'wind_speed_10m_max'->>(elem.idx - 1)::int)::numeric AS wind_speed_kmh,
            (lw.payload->'daily'->'wind_direction_10m_dominant'->>(elem.idx - 1)::int)::numeric AS wind_direction_deg,
            (lw.payload->'daily'->'precipitation_sum'->>(elem.idx - 1)::int)::numeric AS precipitation_mm,
            (lw.payload->'daily'->'snowfall_sum'->>(elem.idx - 1)::int)::numeric AS snowfall_cm,
            (lw.payload->'daily'->'snow_depth_m'->>(elem.idx - 1)::int)::numeric AS snow_depth_m,
            (lw.payload->'daily'->'humidity_percent'->>(elem.idx - 1)::int)::numeric AS humidity_percent,
            (lw.payload->'daily'->'pressure_hpa'->>(elem.idx - 1)::int)::numeric AS pressure_hpa
        FROM latest_weather lw,
        LATERAL jsonb_array_elements_text(lw.payload->'daily'->'time') WITH ORDINALITY AS elem(dt, idx)
    )
    INSERT INTO dwh.fact_weather (
        location_id, time_id, temperature_c, wind_speed_kmh, wind_direction_deg,
        precipitation_mm, snowfall_cm, snow_depth_m, humidity_percent, pressure_hpa,
        is_forecast, updated_at
    )
    SELECT
        location_id, time_id, temperature_c, wind_speed_kmh, wind_direction_deg,
        precipitation_mm, snowfall_cm, snow_depth_m, humidity_percent, pressure_hpa,
        TRUE, NOW()
    FROM unpacked
    ON CONFLICT (location_id, time_id) DO UPDATE SET
        temperature_c = EXCLUDED.temperature_c,
        wind_speed_kmh = EXCLUDED.wind_speed_kmh,
        wind_direction_deg = EXCLUDED.wind_direction_deg,
        precipitation_mm = EXCLUDED.precipitation_mm,
        snowfall_cm = EXCLUDED.snowfall_cm,
        snow_depth_m = EXCLUDED.snow_depth_m,
        humidity_percent = EXCLUDED.humidity_percent,
        pressure_hpa = EXCLUDED.pressure_hpa,
        is_forecast = EXCLUDED.is_forecast,
        updated_at = NOW();

    RAISE NOTICE '2. Ładowanie alertów TOPR i TPN do dwh.fact_trail_alert...';
    INSERT INTO dwh.fact_trail_alert (
        location_id, time_id, published_at, avalanche_level, alert_text, inserted_at
    )
    SELECT
        NULL AS location_id,
        TO_CHAR((api_payload::jsonb ->> 'scrape_date')::date, 'YYYYMMDD')::int AS time_id,
        inserted_at AS published_at,
        COALESCE((api_payload::jsonb ->> 'avalanche_level')::int, 0) AS avalanche_level,
        '[' || (api_payload::jsonb ->> 'source') || '] ' || (api_payload::jsonb ->> 'alert_text') AS alert_text,
        NOW()
    FROM (
        SELECT DISTINCT ON (api_payload::jsonb ->> 'source')
            api_payload, inserted_at
        FROM staging.raw_alerts
        ORDER BY (api_payload::jsonb ->> 'source'), inserted_at DESC
    ) latest_alerts;

    RAISE NOTICE '3. Ładowanie parkingu do dwh.fact_parking_traffic...';
    INSERT INTO dwh.fact_parking_traffic (
        location_id, time_id, measured_at, available_spots, inserted_at
    )
    SELECT
        (scraped_text::jsonb ->> 'location_id')::bigint AS location_id,
        TO_CHAR(inserted_at::date, 'YYYYMMDD')::int AS time_id,
        inserted_at AS measured_at,
        1000 - ((scraped_text::jsonb ->> 'occupancy_percent')::int * 10) AS available_spots,
        NOW()
    FROM staging.raw_parking
    WHERE (scraped_text::jsonb ->> 'location_id') IS NOT NULL
    ORDER BY inserted_at DESC
    LIMIT 1;

    RAISE NOTICE '✅ Wszystkie tabele faktów zaktualizowane!';
END;
$$;


--
-- TOC entry 243 (class 1255 OID 16392)
-- Name: refresh_topography_master(); Type: PROCEDURE; Schema: dwh; Owner: -
--

CREATE PROCEDURE dwh.refresh_topography_master()
    LANGUAGE plpgsql
    AS $$
BEGIN
    RAISE NOTICE 'Uruchamianie globalnego procesu ładowania topografii...';
    CALL dwh.update_dim_location();
    CALL dwh.update_dim_trail_segment();
    RAISE NOTICE 'Proces główny zakończony pomyślnie.';
END;
$$;


--
-- TOC entry 255 (class 1255 OID 16393)
-- Name: update_dim_location(); Type: PROCEDURE; Schema: dwh; Owner: -
--

CREATE PROCEDURE dwh.update_dim_location()
    LANGUAGE plpgsql
    AS $$
BEGIN
    RAISE NOTICE '1. Ładowanie nazwanych punktów POI z raw_osm_data...';
    INSERT INTO dwh.dim_location (
        location_id, location_name, location_type, elevation_m, latitude, longitude, inserted_at
    )
    OVERRIDING SYSTEM VALUE
    SELECT 
        osm_id AS location_id,
        COALESCE(
            tags ->> 'name', 
            CASE 
                WHEN tags ? 'chains' THEN 'Ubezpieczenia (Łańcuchy) - ' || osm_id
                WHEN tags ? 'safety_rope' THEN 'Ubezpieczenia (Poręczówki) - ' || osm_id
                WHEN tags ->> 'natural' = 'water' THEN 'Staw bezimienny - ' || osm_id
                ELSE 'Punkt nawigacyjny ' || osm_id
            END
        ) AS location_name,
        CASE 
            WHEN tags ->> 'natural' = 'peak' THEN 'Peak'
            WHEN tags ->> 'natural' = 'saddle' THEN 'Saddle'
            WHEN tags ->> 'natural' = 'valley' THEN 'Valley'
            WHEN tags ->> 'natural' = 'waterfall' THEN 'Waterfall'
            WHEN tags ->> 'natural' = 'water' THEN 'Lake'
            WHEN tags ->> 'tourism' IN ('alpine_hut', 'hotel', 'hostel') THEN 'Shelter'
            WHEN tags ->> 'amenity' = 'parking' THEN 'Parking'
            WHEN tags ->> 'amenity' = 'ticket_office' THEN 'Ticket Office'
            WHEN tags ->> 'highway' = 'bus_stop' THEN 'Bus Stop'
            WHEN tags ? 'safety_rope' OR tags ? 'chains' OR tags ? 'ladder' THEN 'Safety Infrastructure'
            ELSE 'Waypoint'
        END AS location_type,
        COALESCE(CAST(CAST(tags ->> 'ele' AS NUMERIC) AS INT4), 0) AS elevation_m,
        lat AS latitude,
        lon AS longitude,
        CURRENT_TIMESTAMP AS inserted_at
    FROM staging.raw_osm_data
    ON CONFLICT (location_id) DO UPDATE SET 
        location_name = EXCLUDED.location_name,
        location_type = EXCLUDED.location_type,
        elevation_m = EXCLUDED.elevation_m,
        latitude = EXCLUDED.latitude,
        longitude = EXCLUDED.longitude,
        inserted_at = CURRENT_TIMESTAMP;

    RAISE NOTICE '2. Wyciąganie MIKRO-WĘZŁÓW ze szlaków...';
    WITH NodesList AS (
        SELECT 
            osm_id, n.ordinality AS idx, CAST(n.value AS INT8) AS node_id
        FROM staging.raw_trails, jsonb_array_elements(api_payload -> 'nodes') WITH ORDINALITY AS n
    ),
    GeomList AS (
        SELECT 
            osm_id, g.ordinality AS idx, CAST(g.value ->> 'lat' AS FLOAT8) AS latitude, CAST(g.value ->> 'lon' AS FLOAT8) AS longitude
        FROM staging.raw_trails, jsonb_array_elements(api_payload -> 'geometry') WITH ORDINALITY AS g
    )
    INSERT INTO dwh.dim_location (location_id, location_name, location_type, elevation_m, latitude, longitude, inserted_at)
    OVERRIDING SYSTEM VALUE
    SELECT DISTINCT 
        n.node_id AS location_id,
        'Węzeł szlaku (' || n.node_id || ')' AS location_name,
        'Junction' AS location_type,
        0 AS elevation_m,
        g.latitude,
        g.longitude,
        CURRENT_TIMESTAMP
    FROM NodesList n
    JOIN GeomList g ON n.osm_id = g.osm_id AND n.idx = g.idx
    ON CONFLICT (location_id) DO NOTHING;
END;
$$;


--
-- TOC entry 257 (class 1255 OID 16394)
-- Name: update_dim_trail_segment(); Type: PROCEDURE; Schema: dwh; Owner: -
--

CREATE PROCEDURE dwh.update_dim_trail_segment()
    LANGUAGE plpgsql
    AS $$
BEGIN
    RAISE NOTICE 'Odbudowa mikro-odcinków szlaków...';
    TRUNCATE TABLE dwh.dim_trail_segment RESTART IDENTITY CASCADE;

    WITH Nodes AS (
        SELECT 
            osm_id, api_payload, CAST(n.value AS INT8) AS node_id, n.ordinality AS seq_num
        FROM staging.raw_trails, jsonb_array_elements(api_payload -> 'nodes') WITH ORDINALITY AS n
    )
    INSERT INTO dwh.dim_trail_segment (
        start_location_id, end_location_id, segment_name, difficulty_level, distance_m, duration_minutes, is_oneway, inserted_at
    )
    SELECT 
        f1.node_id AS start_location_id,
        f2.node_id AS end_location_id,
        CAST(f1.api_payload ->> 'name' AS VARCHAR) AS segment_name,
        CAST(f1.api_payload ->> 'difficulty_level' AS INT4) AS difficulty_level,
        0,
        0,
        (
            (f1.api_payload -> 'tags' ->> 'oneway:foot') = 'yes'
            OR (
                (f1.api_payload -> 'tags' ->> 'oneway') = 'yes'
                AND COALESCE(f1.api_payload -> 'tags' ->> 'highway', '') IN ('path', 'footway', 'steps', 'via_ferrata')
            )
        ) AS is_oneway,
        CURRENT_TIMESTAMP
    FROM Nodes f1
    JOIN Nodes f2 ON f1.osm_id = f2.osm_id AND f1.seq_num + 1 = f2.seq_num;

    RAISE NOTICE 'Przeliczanie fizyki i odległości na mikro-odcinkach...';
    WITH TrailMath AS (
        SELECT 
            ts.segment_id,
            CASE 
                WHEN start_loc.elevation_m > 0 AND end_loc.elevation_m > 0 AND end_loc.elevation_m > start_loc.elevation_m 
                THEN end_loc.elevation_m - start_loc.elevation_m 
                ELSE 0 
            END AS ascent_m,
            6371000 * ACOS(
                LEAST(1.0, GREATEST(-1.0, 
                    COS(RADIANS(start_loc.latitude)) * COS(RADIANS(end_loc.latitude)) * COS(RADIANS(end_loc.longitude) - RADIANS(start_loc.longitude)) +
                    SIN(RADIANS(start_loc.latitude)) * SIN(RADIANS(end_loc.latitude))
                ))
            ) AS distance_straight_m
        FROM dwh.dim_trail_segment ts
        JOIN dwh.dim_location start_loc ON ts.start_location_id = start_loc.location_id
        JOIN dwh.dim_location end_loc ON ts.end_location_id = end_loc.location_id
    )
    UPDATE dwh.dim_trail_segment target
    SET 
        distance_m = ROUND((tm.distance_straight_m * 1.3)::numeric, 2),
        duration_minutes = ROUND((((tm.distance_straight_m * 1.3) / 1000.0 * 15.0) + (tm.ascent_m / 100.0 * 10.0))::numeric, 2)
    FROM TrailMath tm
    WHERE target.segment_id = tm.segment_id;

    RAISE NOTICE '✅ Graf krawędzi zsynchronizowany!';
END;
$$;


SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- TOC entry 221 (class 1259 OID 16395)
-- Name: dim_location; Type: TABLE; Schema: dwh; Owner: -
--

CREATE TABLE dwh.dim_location (
    location_id bigint NOT NULL,
    location_name character varying(255) NOT NULL,
    location_type character varying(100) NOT NULL,
    elevation_m integer NOT NULL,
    latitude double precision NOT NULL,
    longitude double precision NOT NULL,
    inserted_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT dim_location_elevation_m_check CHECK ((elevation_m >= 0))
);


--
-- TOC entry 222 (class 1259 OID 16406)
-- Name: dim_location_location_id_seq; Type: SEQUENCE; Schema: dwh; Owner: -
--

ALTER TABLE dwh.dim_location ALTER COLUMN location_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME dwh.dim_location_location_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- TOC entry 223 (class 1259 OID 16407)
-- Name: dim_time; Type: TABLE; Schema: dwh; Owner: -
--

CREATE TABLE dwh.dim_time (
    time_id integer NOT NULL,
    full_date date NOT NULL,
    year integer NOT NULL,
    month integer NOT NULL,
    is_weekend boolean NOT NULL,
    season character varying(10) NOT NULL,
    inserted_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT dim_time_season_check CHECK (((season)::text = ANY (ARRAY[('Summer'::character varying)::text, ('Winter'::character varying)::text])))
);


--
-- TOC entry 224 (class 1259 OID 16418)
-- Name: dim_trail_segment; Type: TABLE; Schema: dwh; Owner: -
--

CREATE TABLE dwh.dim_trail_segment (
    segment_id integer NOT NULL,
    start_location_id bigint NOT NULL,
    end_location_id bigint NOT NULL,
    segment_name character varying(255) NOT NULL,
    difficulty_level integer NOT NULL,
    duration_minutes numeric(10,2) NOT NULL,
    inserted_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP,
    distance_m numeric(10,2),
    is_oneway boolean DEFAULT false,
    CONSTRAINT dim_trail_segment_difficulty_level_check CHECK (((difficulty_level >= 1) AND (difficulty_level <= 10))),
    CONSTRAINT dim_trail_segment_duration_minutes_check CHECK ((duration_minutes >= (0)::numeric))
);


--
-- TOC entry 225 (class 1259 OID 16430)
-- Name: dim_trail_segment_segment_id_seq; Type: SEQUENCE; Schema: dwh; Owner: -
--

ALTER TABLE dwh.dim_trail_segment ALTER COLUMN segment_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME dwh.dim_trail_segment_segment_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- TOC entry 226 (class 1259 OID 16431)
-- Name: fact_parking_traffic; Type: TABLE; Schema: dwh; Owner: -
--

CREATE TABLE dwh.fact_parking_traffic (
    traffic_id bigint NOT NULL,
    location_id bigint NOT NULL,
    time_id integer NOT NULL,
    measured_at timestamp without time zone NOT NULL,
    available_spots integer NOT NULL,
    inserted_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fact_parking_traffic_available_spots_check CHECK ((available_spots >= 0))
);


--
-- TOC entry 227 (class 1259 OID 16441)
-- Name: fact_parking_traffic_traffic_id_seq; Type: SEQUENCE; Schema: dwh; Owner: -
--

ALTER TABLE dwh.fact_parking_traffic ALTER COLUMN traffic_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME dwh.fact_parking_traffic_traffic_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- TOC entry 228 (class 1259 OID 16442)
-- Name: fact_trail_alert; Type: TABLE; Schema: dwh; Owner: -
--

CREATE TABLE dwh.fact_trail_alert (
    alert_id integer NOT NULL,
    location_id bigint,
    time_id integer NOT NULL,
    published_at timestamp without time zone NOT NULL,
    avalanche_level integer,
    alert_text text NOT NULL,
    inserted_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fact_trail_alert_avalanche_level_check CHECK (((avalanche_level >= 0) AND (avalanche_level <= 5)))
);


--
-- TOC entry 229 (class 1259 OID 16454)
-- Name: fact_trail_alert_alert_id_seq; Type: SEQUENCE; Schema: dwh; Owner: -
--

ALTER TABLE dwh.fact_trail_alert ALTER COLUMN alert_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME dwh.fact_trail_alert_alert_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- TOC entry 230 (class 1259 OID 16455)
-- Name: fact_weather; Type: TABLE; Schema: dwh; Owner: -
--

CREATE TABLE dwh.fact_weather (
    location_id bigint NOT NULL,
    time_id integer NOT NULL,
    temperature_c double precision,
    wind_speed_kmh double precision,
    wind_direction_deg integer,
    precipitation_mm double precision,
    snowfall_cm double precision,
    snow_depth_m double precision,
    humidity_percent integer,
    pressure_hpa double precision,
    is_forecast boolean,
    updated_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);


--
-- TOC entry 242 (class 1259 OID 20897)
-- Name: v_rag_context_enriched; Type: VIEW; Schema: dwh; Owner: -
--

CREATE VIEW dwh.v_rag_context_enriched AS
 SELECT s_loc.location_name AS start_point,
    e_loc.location_name AS end_point,
    (((((((((((((((('Odcinek: '::text || (COALESCE(ts.segment_name, 'Szlak'::character varying))::text) || ' ('::text) || (s_loc.location_name)::text) || ' -> '::text) || (e_loc.location_name)::text) || ') | '::text) || 'Dystans: '::text) || COALESCE(ts.distance_m, (0)::numeric)) || ' m | '::text) || 'Czas wejścia: '::text) || COALESCE(ts.duration_minutes, (0)::numeric)) || ' min | '::text) || 'Trudność: '::text) || COALESCE(ts.difficulty_level, 1)) || '/5'::text) ||
        CASE
            WHEN ts.is_oneway THEN ' | UWAGA: SZLAK JEDNOKIERUNKOWY'::text
            ELSE ''::text
        END) AS final_rag_chunk
   FROM ((dwh.dim_trail_segment ts
     JOIN dwh.dim_location s_loc ON ((ts.start_location_id = s_loc.location_id)))
     JOIN dwh.dim_location e_loc ON ((ts.end_location_id = e_loc.location_id)));


--
-- TOC entry 232 (class 1259 OID 16488)
-- Name: v_spatial_locations_unique; Type: VIEW; Schema: dwh; Owner: -
--

CREATE VIEW dwh.v_spatial_locations_unique AS
 SELECT DISTINCT ON ((lower((location_name)::text))) location_id,
    location_name,
    location_type,
    elevation_m,
    latitude,
    longitude
   FROM dwh.dim_location
  WHERE ((latitude IS NOT NULL) AND (longitude IS NOT NULL) AND (location_name IS NOT NULL) AND ((location_name)::text <> ''::text))
  ORDER BY (lower((location_name)::text)), location_id;


--
-- TOC entry 233 (class 1259 OID 16492)
-- Name: raw_alerts; Type: TABLE; Schema: staging; Owner: -
--

CREATE TABLE staging.raw_alerts (
    raw_id integer NOT NULL,
    api_payload jsonb,
    inserted_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);


--
-- TOC entry 234 (class 1259 OID 16499)
-- Name: raw_alerts_raw_id_seq; Type: SEQUENCE; Schema: staging; Owner: -
--

ALTER TABLE staging.raw_alerts ALTER COLUMN raw_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME staging.raw_alerts_raw_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- TOC entry 235 (class 1259 OID 16500)
-- Name: raw_osm_data; Type: TABLE; Schema: staging; Owner: -
--

CREATE TABLE staging.raw_osm_data (
    id bigint NOT NULL,
    osm_id bigint,
    osm_type character varying(50),
    tags jsonb NOT NULL,
    lat double precision,
    lon double precision,
    inserted_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);


--
-- TOC entry 236 (class 1259 OID 16508)
-- Name: raw_osm_data_id_seq; Type: SEQUENCE; Schema: staging; Owner: -
--

ALTER TABLE staging.raw_osm_data ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME staging.raw_osm_data_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- TOC entry 231 (class 1259 OID 16471)
-- Name: raw_parking; Type: TABLE; Schema: staging; Owner: -
--

CREATE TABLE staging.raw_parking (
    id bigint NOT NULL,
    location_id_requested bigint,
    scraped_text text,
    inserted_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);


--
-- TOC entry 237 (class 1259 OID 16509)
-- Name: raw_parking_id_seq; Type: SEQUENCE; Schema: staging; Owner: -
--

ALTER TABLE staging.raw_parking ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME staging.raw_parking_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- TOC entry 238 (class 1259 OID 16510)
-- Name: raw_trails; Type: TABLE; Schema: staging; Owner: -
--

CREATE TABLE staging.raw_trails (
    raw_id integer NOT NULL,
    api_payload jsonb,
    osm_id bigint
);


--
-- TOC entry 239 (class 1259 OID 16516)
-- Name: raw_trails_raw_id_seq; Type: SEQUENCE; Schema: staging; Owner: -
--

ALTER TABLE staging.raw_trails ALTER COLUMN raw_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME staging.raw_trails_raw_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- TOC entry 240 (class 1259 OID 16517)
-- Name: raw_weather; Type: TABLE; Schema: staging; Owner: -
--

CREATE TABLE staging.raw_weather (
    id bigint NOT NULL,
    location_id_requested bigint,
    api_payload jsonb NOT NULL,
    inserted_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);


--
-- TOC entry 241 (class 1259 OID 16525)
-- Name: raw_weather_id_seq; Type: SEQUENCE; Schema: staging; Owner: -
--

ALTER TABLE staging.raw_weather ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME staging.raw_weather_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- TOC entry 4946 (class 2606 OID 20856)
-- Name: fact_weather fact_weather_pkey; Type: CONSTRAINT; Schema: dwh; Owner: -
--

ALTER TABLE ONLY dwh.fact_weather
    ADD CONSTRAINT fact_weather_pkey PRIMARY KEY (location_id, time_id);


--
-- TOC entry 4936 (class 2606 OID 18905)
-- Name: dim_location pk_dim_location; Type: CONSTRAINT; Schema: dwh; Owner: -
--

ALTER TABLE ONLY dwh.dim_location
    ADD CONSTRAINT pk_dim_location PRIMARY KEY (location_id);


--
-- TOC entry 4938 (class 2606 OID 18907)
-- Name: dim_time pk_dim_time; Type: CONSTRAINT; Schema: dwh; Owner: -
--

ALTER TABLE ONLY dwh.dim_time
    ADD CONSTRAINT pk_dim_time PRIMARY KEY (time_id);


--
-- TOC entry 4940 (class 2606 OID 18909)
-- Name: dim_trail_segment pk_dim_trail_segment; Type: CONSTRAINT; Schema: dwh; Owner: -
--

ALTER TABLE ONLY dwh.dim_trail_segment
    ADD CONSTRAINT pk_dim_trail_segment PRIMARY KEY (segment_id);


--
-- TOC entry 4942 (class 2606 OID 18911)
-- Name: fact_parking_traffic pk_fact_parking_traffic; Type: CONSTRAINT; Schema: dwh; Owner: -
--

ALTER TABLE ONLY dwh.fact_parking_traffic
    ADD CONSTRAINT pk_fact_parking_traffic PRIMARY KEY (traffic_id);


--
-- TOC entry 4944 (class 2606 OID 18913)
-- Name: fact_trail_alert pk_fact_trail_alert; Type: CONSTRAINT; Schema: dwh; Owner: -
--

ALTER TABLE ONLY dwh.fact_trail_alert
    ADD CONSTRAINT pk_fact_trail_alert PRIMARY KEY (alert_id);


--
-- TOC entry 4950 (class 2606 OID 18915)
-- Name: raw_alerts raw_alerts_pkey; Type: CONSTRAINT; Schema: staging; Owner: -
--

ALTER TABLE ONLY staging.raw_alerts
    ADD CONSTRAINT raw_alerts_pkey PRIMARY KEY (raw_id);


--
-- TOC entry 4952 (class 2606 OID 18917)
-- Name: raw_osm_data raw_osm_data_pkey; Type: CONSTRAINT; Schema: staging; Owner: -
--

ALTER TABLE ONLY staging.raw_osm_data
    ADD CONSTRAINT raw_osm_data_pkey PRIMARY KEY (id);


--
-- TOC entry 4948 (class 2606 OID 18919)
-- Name: raw_parking raw_parking_pkey; Type: CONSTRAINT; Schema: staging; Owner: -
--

ALTER TABLE ONLY staging.raw_parking
    ADD CONSTRAINT raw_parking_pkey PRIMARY KEY (id);


--
-- TOC entry 4956 (class 2606 OID 18921)
-- Name: raw_trails raw_trails_pkey; Type: CONSTRAINT; Schema: staging; Owner: -
--

ALTER TABLE ONLY staging.raw_trails
    ADD CONSTRAINT raw_trails_pkey PRIMARY KEY (raw_id);


--
-- TOC entry 4960 (class 2606 OID 18923)
-- Name: raw_weather raw_weather_pkey; Type: CONSTRAINT; Schema: staging; Owner: -
--

ALTER TABLE ONLY staging.raw_weather
    ADD CONSTRAINT raw_weather_pkey PRIMARY KEY (id);


--
-- TOC entry 4954 (class 2606 OID 18925)
-- Name: raw_osm_data unique_osm_id; Type: CONSTRAINT; Schema: staging; Owner: -
--

ALTER TABLE ONLY staging.raw_osm_data
    ADD CONSTRAINT unique_osm_id UNIQUE (osm_id);


--
-- TOC entry 4958 (class 2606 OID 18927)
-- Name: raw_trails unique_trail_osm_id; Type: CONSTRAINT; Schema: staging; Owner: -
--

ALTER TABLE ONLY staging.raw_trails
    ADD CONSTRAINT unique_trail_osm_id UNIQUE (osm_id);


--
-- TOC entry 4967 (class 2606 OID 20858)
-- Name: fact_weather fact_weather_location_id_fkey; Type: FK CONSTRAINT; Schema: dwh; Owner: -
--

ALTER TABLE ONLY dwh.fact_weather
    ADD CONSTRAINT fact_weather_location_id_fkey FOREIGN KEY (location_id) REFERENCES dwh.dim_location(location_id);


--
-- TOC entry 4968 (class 2606 OID 18933)
-- Name: fact_weather fact_weather_time_id_fkey; Type: FK CONSTRAINT; Schema: dwh; Owner: -
--

ALTER TABLE ONLY dwh.fact_weather
    ADD CONSTRAINT fact_weather_time_id_fkey FOREIGN KEY (time_id) REFERENCES dwh.dim_time(time_id);


--
-- TOC entry 4965 (class 2606 OID 20874)
-- Name: fact_trail_alert fk_alert_location; Type: FK CONSTRAINT; Schema: dwh; Owner: -
--

ALTER TABLE ONLY dwh.fact_trail_alert
    ADD CONSTRAINT fk_alert_location FOREIGN KEY (location_id) REFERENCES dwh.dim_location(location_id);


--
-- TOC entry 4966 (class 2606 OID 18943)
-- Name: fact_trail_alert fk_alert_time; Type: FK CONSTRAINT; Schema: dwh; Owner: -
--

ALTER TABLE ONLY dwh.fact_trail_alert
    ADD CONSTRAINT fk_alert_time FOREIGN KEY (time_id) REFERENCES dwh.dim_time(time_id);


--
-- TOC entry 4961 (class 2606 OID 18948)
-- Name: dim_trail_segment fk_end_location; Type: FK CONSTRAINT; Schema: dwh; Owner: -
--

ALTER TABLE ONLY dwh.dim_trail_segment
    ADD CONSTRAINT fk_end_location FOREIGN KEY (end_location_id) REFERENCES dwh.dim_location(location_id);


--
-- TOC entry 4962 (class 2606 OID 18953)
-- Name: dim_trail_segment fk_start_location; Type: FK CONSTRAINT; Schema: dwh; Owner: -
--

ALTER TABLE ONLY dwh.dim_trail_segment
    ADD CONSTRAINT fk_start_location FOREIGN KEY (start_location_id) REFERENCES dwh.dim_location(location_id);


--
-- TOC entry 4963 (class 2606 OID 20868)
-- Name: fact_parking_traffic fk_traffic_location; Type: FK CONSTRAINT; Schema: dwh; Owner: -
--

ALTER TABLE ONLY dwh.fact_parking_traffic
    ADD CONSTRAINT fk_traffic_location FOREIGN KEY (location_id) REFERENCES dwh.dim_location(location_id);


--
-- TOC entry 4964 (class 2606 OID 18963)
-- Name: fact_parking_traffic fk_traffic_time; Type: FK CONSTRAINT; Schema: dwh; Owner: -
--

ALTER TABLE ONLY dwh.fact_parking_traffic
    ADD CONSTRAINT fk_traffic_time FOREIGN KEY (time_id) REFERENCES dwh.dim_time(time_id);


-- Completed on 2026-11-29 06:18:28

--
-- PostgreSQL database dump complete
--

\unrestrict Eq3ePZhUcpAAT8Gkm1Rh7W3t7ZUFipBDl4Hmfkugu6OnsiZyS4dwd7Cpw0iNDJ2

