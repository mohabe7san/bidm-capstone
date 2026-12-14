-- ============================================================================
-- BIDM capstone, stage 3: the five OLAP operations against warehouse_bidm.sqlite
-- ============================================================================
-- Every query below runs unchanged against the SQLite warehouse built by
-- etl_build_warehouse.py. Two SQLite notes:
--   * SQLite has no ROLLUP/CUBE/GROUPING SETS, so roll-up and drill-down are
--     written as explicit UNION ALL branches over the same base set. Each
--     branch is one level of the hierarchy, which is what a ROLLUP produces.
--   * SQLite has no PIVOT keyword, so the pivot is conditional aggregation
--     (SUM/AVG over CASE WHEN). Same result shape as PIVOT.
-- Conventions: late rate = AVG(late_delivery_risk) on 0/1, so it is a share;
-- profit = SUM(profit_per_line); one row of the fact = one order line.
-- Each query is preceded by the marker the runner splits on.
--
--   Q1  SLICE       order_status = 'COMPLETE'                     (one member)
--   Q2  DICE        segment x market x year subsets               (3 dims)
--   Q3  ROLL-UP     country -> region -> market -> ALL, First Class 2017
--   Q4  DRILL-DOWN  department -> category -> product, Standard Class
--   Q5  PIVOT       quarter x shipping mode, late rate and profit
-- ============================================================================

-- === QUERY 1 | SLICE | Slice the cube on one member: order_status = 'COMPLETE'
-- Business question: 7,754 lines are 'Shipping canceled' and 4,062 are
-- SUSPECTED_FRAUD, and neither can ever be late. Which shipping mode is
-- really underperforming once the cube is sliced to orders that actually
-- completed? A slice fixes ONE dimension member and leaves the rest intact.
SELECT sm.shipping_mode,
       COUNT(*)                                        AS order_lines,
       COUNT(DISTINCT f.source_order_id)               AS orders,
       ROUND(AVG(f.late_delivery_risk), 4)             AS late_rate,
       ROUND(SUM(f.sales), 2)                          AS sales,
       ROUND(SUM(f.profit_per_line), 2)                AS profit,
       ROUND(SUM(f.profit_per_line) / SUM(f.sales), 4) AS margin
FROM fact_order_lines f
JOIN dim_order_status  os ON os.order_status_key  = f.order_status_key
JOIN dim_shipping_mode sm ON sm.shipping_mode_key = f.shipping_mode_key
WHERE os.order_status = 'COMPLETE'          -- <<< the slice
GROUP BY sm.shipping_mode
ORDER BY late_rate DESC;

-- === QUERY 2 | DICE | Dice on three dimensions at once
-- Business question: in the two weakest markets (Africa, Pacific Asia) and
-- across the two B2B segments (Corporate, Home Office) in 2016-2017, which
-- combinations carry volume without profit? A dice selects a sub-cube by
-- restricting several dimensions to member lists.
SELECT g.market,
       c.segment,
       d.year                                   AS order_year,
       COUNT(*)                                 AS order_lines,
       ROUND(SUM(f.sales), 2)                   AS sales,
       ROUND(SUM(f.profit_per_line), 2)         AS profit,
       ROUND(SUM(f.profit_per_line) / SUM(f.sales), 4) AS margin,
       ROUND(AVG(f.late_delivery_risk), 4)      AS late_rate
FROM fact_order_lines f
JOIN dim_geography g ON g.geography_key = f.geography_key
JOIN dim_customer  c ON c.customer_key  = f.customer_key
JOIN dim_date      d ON d.date_key      = f.order_date_key
WHERE g.market  IN ('Africa', 'Pacific Asia')            -- dice: geography
  AND c.segment IN ('Corporate', 'Home Office')          -- dice: customer
  AND d.year    IN (2016, 2017)                          -- dice: time
GROUP BY g.market, c.segment, d.year
ORDER BY profit ASC;

-- === QUERY 3 | ROLL-UP | country -> region -> market -> grand total
-- Business question: for First Class in 2017 (8,021 lines, 91 countries),
-- how much of the late-delivery problem and the profit sits at each level of
-- the geography hierarchy? Rolling up shows whether a bad number belongs to
-- one country or to the whole region. Slice: shipping mode = First Class.
-- Dice: the four quarters of 2017.
WITH base AS (
    SELECT g.market, g.region, g.country,
           f.sales, f.profit_per_line, f.late_delivery_risk
    FROM fact_order_lines f
    JOIN dim_geography     g  ON g.geography_key     = f.geography_key
    JOIN dim_shipping_mode sm ON sm.shipping_mode_key = f.shipping_mode_key
    JOIN dim_date          d  ON d.date_key          = f.order_date_key
    WHERE sm.shipping_mode = 'First Class'                       -- slice
      AND d.year = 2017 AND d.quarter IN (1, 2, 3, 4)            -- dice: 2017
)
SELECT 1 AS level_no, 'country' AS rollup_level,
       market, region, country,
       COUNT(*)                            AS order_lines,
       ROUND(AVG(late_delivery_risk), 4)   AS late_rate,
       ROUND(SUM(sales), 2)                AS sales,
       ROUND(SUM(profit_per_line), 2)      AS profit
FROM base GROUP BY market, region, country
UNION ALL
SELECT 2, 'region', market, region, 'ALL countries',
       COUNT(*), ROUND(AVG(late_delivery_risk), 4),
       ROUND(SUM(sales), 2), ROUND(SUM(profit_per_line), 2)
FROM base GROUP BY market, region
UNION ALL
SELECT 3, 'market', market, 'ALL regions', 'ALL countries',
       COUNT(*), ROUND(AVG(late_delivery_risk), 4),
       ROUND(SUM(sales), 2), ROUND(SUM(profit_per_line), 2)
FROM base GROUP BY market
UNION ALL
SELECT 4, 'grand total', 'ALL markets', 'ALL regions', 'ALL countries',
       COUNT(*), ROUND(AVG(late_delivery_risk), 4),
       ROUND(SUM(sales), 2), ROUND(SUM(profit_per_line), 2)
FROM base
ORDER BY market, level_no, region, country;

-- === QUERY 4 | DRILL-DOWN | department -> category -> product, Standard Class
-- Business question: Standard Class is 107,752 of the 180,519 lines, so its
-- profit mix matters more than any other mode's. Where does that profit come
-- from, product by product? The drill walks down the snowflake one level at a
-- time: all 11 departments, then every category of the strongest department,
-- then its ten best products. (Each category holds only 2.3 products on
-- average - 118 products over 51 categories, 26 categories hold exactly one -
-- so the product level is capped at ten for readability rather than because
-- the hierarchy is short.)
WITH std AS (
    SELECT dpt.department_name, cat.category_name, p.product_name,
           f.sales, f.profit_per_line, f.late_delivery_risk
    FROM fact_order_lines f
    JOIN dim_product       p   ON p.product_key        = f.product_key
    JOIN dim_category      cat ON cat.category_key     = p.category_key
    JOIN dim_department    dpt ON dpt.department_key   = cat.department_key
    JOIN dim_shipping_mode sm  ON sm.shipping_mode_key = f.shipping_mode_key
    WHERE sm.shipping_mode = 'Standard Class'          -- <<< the slice
),
top_dept AS (
    SELECT department_name FROM std
    GROUP BY department_name ORDER BY SUM(profit_per_line) DESC LIMIT 1
),
cat_level AS (
    SELECT department_name, category_name, COUNT(*) AS order_lines,
           SUM(sales) AS sales, SUM(profit_per_line) AS profit,
           AVG(late_delivery_risk) AS late_rate
    FROM std WHERE department_name = (SELECT department_name FROM top_dept)
    GROUP BY department_name, category_name
),
prod_level AS (
    SELECT * FROM (
        SELECT department_name, category_name, product_name, COUNT(*) AS order_lines,
               SUM(sales) AS sales, SUM(profit_per_line) AS profit,
               AVG(late_delivery_risk) AS late_rate
        FROM std WHERE department_name = (SELECT department_name FROM top_dept)
        GROUP BY department_name, category_name, product_name
        ORDER BY profit DESC LIMIT 10
    )
)
SELECT 1 AS level_no, 'department' AS drill_level,
       department_name, 'ALL categories' AS category_name, 'ALL products' AS product_name,
       COUNT(*) AS order_lines, ROUND(SUM(sales), 2) AS sales,
       ROUND(SUM(profit_per_line), 2) AS profit,
       ROUND(AVG(late_delivery_risk), 4) AS late_rate
FROM std GROUP BY department_name
UNION ALL
SELECT 2, 'category', department_name, category_name, 'ALL products',
       order_lines, ROUND(sales, 2), ROUND(profit, 2), ROUND(late_rate, 4)
FROM cat_level
UNION ALL
SELECT 3, 'product', department_name, category_name, product_name,
       order_lines, ROUND(sales, 2), ROUND(profit, 2), ROUND(late_rate, 4)
FROM prod_level
ORDER BY level_no, profit DESC;

-- === QUERY 5 | PIVOT | quarter (rows) x shipping mode (columns)
-- Business question: does the late-delivery gap between shipping modes move
-- over time, and what does each mode earn per quarter? Cross-tabulating the
-- two dimensions puts 13 quarters against 4 modes on one page, so a mode that
-- is improving (or deteriorating) is visible at a glance.
SELECT d.year_quarter,
       ROUND(AVG(CASE WHEN sm.shipping_mode = 'First Class'    THEN f.late_delivery_risk END), 4) AS late_first_class,
       ROUND(AVG(CASE WHEN sm.shipping_mode = 'Second Class'   THEN f.late_delivery_risk END), 4) AS late_second_class,
       ROUND(AVG(CASE WHEN sm.shipping_mode = 'Standard Class' THEN f.late_delivery_risk END), 4) AS late_standard_class,
       ROUND(AVG(CASE WHEN sm.shipping_mode = 'Same Day'       THEN f.late_delivery_risk END), 4) AS late_same_day,
       ROUND(SUM(CASE WHEN sm.shipping_mode = 'First Class'    THEN f.profit_per_line END), 0)     AS profit_first_class,
       ROUND(SUM(CASE WHEN sm.shipping_mode = 'Second Class'   THEN f.profit_per_line END), 0)     AS profit_second_class,
       ROUND(SUM(CASE WHEN sm.shipping_mode = 'Standard Class' THEN f.profit_per_line END), 0)     AS profit_standard_class,
       ROUND(SUM(CASE WHEN sm.shipping_mode = 'Same Day'       THEN f.profit_per_line END), 0)     AS profit_same_day
FROM fact_order_lines f
JOIN dim_date          d  ON d.date_key          = f.order_date_key
JOIN dim_shipping_mode sm ON sm.shipping_mode_key = f.shipping_mode_key
GROUP BY d.year_quarter
ORDER BY d.year_quarter;
