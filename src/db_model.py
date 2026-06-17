import os
import duckdb
import pandas as pd

def setup_database(db_path=":memory:", data_dir="src/database"):
    """
    Initializes a DuckDB connection, loads Olist CSV datasets, 
    and models them into a Star Schema.
    """
    # Create database connection
    con = duckdb.connect(database=db_path)
    
    # Define paths for datasets
    datasets = {
        "raw_customers": os.path.join(data_dir, "olist_customers_dataset.csv"),
        "raw_geolocation": os.path.join(data_dir, "olist_geolocation_dataset.csv"),
        "raw_order_items": os.path.join(data_dir, "olist_order_items_dataset.csv"),
        "raw_order_payments": os.path.join(data_dir, "olist_order_payments_dataset.csv"),
        "raw_order_reviews": os.path.join(data_dir, "olist_order_reviews_dataset.csv"),
        "raw_orders": os.path.join(data_dir, "olist_orders_dataset.csv"),
        "raw_products": os.path.join(data_dir, "olist_products_dataset.csv"),
        "raw_sellers": os.path.join(data_dir, "olist_sellers_dataset.csv"),
    }
    
    # Load raw datasets into DuckDB
    for table_name, file_path in datasets.items():
        if not os.path.exists(file_path):
            raise FileNotFoundError(f"Dataset file not found: {file_path}")
        con.execute(f"CREATE OR REPLACE TABLE {table_name} AS SELECT * FROM read_csv_auto('{file_path}');")
    
    # Handle the translation dataset separately to clean the BOM (\ufeff) character from headers
    translation_path = os.path.join(data_dir, "product_category_name_translation.csv")
    if not os.path.exists(translation_path):
        raise FileNotFoundError(f"Translation file not found: {translation_path}")
    
    # Read with pandas to easily strip BOM
    df_trans = pd.read_csv(translation_path)
    df_trans.columns = [col.replace("\ufeff", "") for col in df_trans.columns]
    con.register("temp_category_translation", df_trans)
    con.execute("CREATE OR REPLACE TABLE raw_category_translation AS SELECT * FROM temp_category_translation;")
    con.execute("DROP VIEW temp_category_translation;")

    # 1. Dimension: dim_customers
    con.execute("""
    CREATE OR REPLACE TABLE dim_customers AS
    SELECT 
        customer_id,
        customer_unique_id,
        customer_zip_code_prefix,
        customer_city,
        customer_state
    FROM raw_customers;
    """)

    # 2. Dimension: dim_sellers
    con.execute("""
    CREATE OR REPLACE TABLE dim_sellers AS
    SELECT 
        seller_id,
        seller_zip_code_prefix,
        seller_city,
        seller_state
    FROM raw_sellers;
    """)

    # 3. Dimension: dim_products
    con.execute("""
    CREATE OR REPLACE TABLE dim_products AS
    SELECT 
        p.product_id,
        p.product_category_name,
        COALESCE(t.product_category_name_english, p.product_category_name) AS product_category_name_english,
        p.product_weight_g,
        p.product_length_cm,
        p.product_height_cm,
        p.product_width_cm,
        (p.product_length_cm * p.product_height_cm * p.product_width_cm) AS product_volume_cm3
    FROM raw_products p
    LEFT JOIN raw_category_translation t 
      ON p.product_category_name = t.product_category_name;
    """)

    # 4. Dimension: dim_payments (Aggregated to Order Level)
    con.execute("""
    CREATE OR REPLACE TABLE dim_payments AS
    SELECT 
        order_id,
        COUNT(payment_sequential) AS payment_sequential_count,
        -- The payment type with the highest value is considered primary
        ARG_MAX(payment_type, payment_value) AS primary_payment_type,
        MAX(payment_installments) AS max_payment_installments,
        SUM(payment_value) AS total_payment_value
    FROM raw_order_payments
    GROUP BY order_id;
    """)

    # 5. Dimension: dim_geolocation (Aggregated to ZIP Prefix Level)
    con.execute("""
    CREATE OR REPLACE TABLE dim_geolocation AS
    SELECT 
        geolocation_zip_code_prefix,
        AVG(geolocation_lat) AS geolocation_lat,
        AVG(geolocation_lng) AS geolocation_lng,
        MODE(geolocation_city) AS geolocation_city,
        MODE(geolocation_state) AS geolocation_state
    FROM raw_geolocation
    GROUP BY geolocation_zip_code_prefix;
    """)

    # 6. Dimension: dim_time (Derived from Orders)
    con.execute("""
    CREATE OR REPLACE TABLE dim_time AS
    SELECT DISTINCT
        CAST(order_purchase_timestamp AS DATE) AS date_key,
        EXTRACT(year FROM order_purchase_timestamp) AS year,
        EXTRACT(quarter FROM order_purchase_timestamp) AS quarter,
        EXTRACT(month FROM order_purchase_timestamp) AS month,
        STRFTIME(order_purchase_timestamp, '%B') AS month_name,
        EXTRACT(day FROM order_purchase_timestamp) AS day,
        EXTRACT(dayofweek FROM order_purchase_timestamp) AS day_of_week,
        STRFTIME(order_purchase_timestamp, '%A') AS day_name
    FROM raw_orders
    WHERE order_purchase_timestamp IS NOT NULL;
    """)

    # Helper: Pre-aggregate reviews to order level
    con.execute("""
    CREATE OR REPLACE TABLE temp_order_reviews AS
    SELECT 
        order_id,
        AVG(review_score) AS review_score,
        -- Keep the longest review comment if multiple exist
        COALESCE(ARG_MAX(review_comment_message, LENGTH(review_comment_message)), '') AS review_comment_message
    FROM raw_order_reviews
    GROUP BY order_id;
    """)

    # 7. Fact Table: fact_order_items
    con.execute("""
    CREATE OR REPLACE TABLE fact_order_items AS
    SELECT
        oi.order_id,
        oi.order_item_id,
        o.customer_id,
        oi.seller_id,
        oi.product_id,
        oi.price,
        oi.freight_value,
        (oi.price + oi.freight_value) AS total_value,
        oi.freight_value / NULLIF(oi.price + oi.freight_value, 0) AS freight_ratio,
        o.order_status,
        
        -- Date timestamps
        CAST(o.order_purchase_timestamp AS TIMESTAMP) AS order_purchase_timestamp,
        CAST(o.order_approved_at AS TIMESTAMP) AS order_approved_at,
        CAST(o.order_delivered_carrier_date AS TIMESTAMP) AS order_delivered_carrier_date,
        CAST(o.order_delivered_customer_date AS TIMESTAMP) AS order_delivered_customer_date,
        CAST(o.order_estimated_delivery_date AS TIMESTAMP) AS order_estimated_delivery_date,
        CAST(oi.shipping_limit_date AS TIMESTAMP) AS shipping_limit_date,
        
        -- Date key for joining with dim_time
        CAST(o.order_purchase_timestamp AS DATE) AS order_purchase_date,
        
        -- Derived delivery speed/delay metrics in days (decimal)
        DATE_DIFF('second', CAST(o.order_purchase_timestamp AS TIMESTAMP), CAST(o.order_delivered_customer_date AS TIMESTAMP)) / 86400.0 AS shipping_duration_days,
        DATE_DIFF('second', CAST(o.order_delivered_carrier_date AS TIMESTAMP), CAST(o.order_delivered_customer_date AS TIMESTAMP)) / 86400.0 AS carrier_duration_days,
        DATE_DIFF('second', CAST(o.order_estimated_delivery_date AS TIMESTAMP), CAST(o.order_delivered_customer_date AS TIMESTAMP)) / 86400.0 AS delivery_delay_days,
        DATE_DIFF('second', CAST(o.order_purchase_timestamp AS TIMESTAMP), CAST(o.order_estimated_delivery_date AS TIMESTAMP)) / 86400.0 AS estimated_shipping_duration_days,
        
        -- Flag indicating if order arrived after estimated delivery date
        CASE 
            WHEN CAST(o.order_delivered_customer_date AS TIMESTAMP) > CAST(o.order_estimated_delivery_date AS TIMESTAMP) THEN 1 
            ELSE 0 
        END AS is_delayed,
        
        r.review_score,
        r.review_comment_message
    FROM raw_order_items oi
    INNER JOIN raw_orders o ON oi.order_id = o.order_id
    LEFT JOIN temp_order_reviews r ON oi.order_id = r.order_id;
    """)

    # Clean up temporary reviews table
    con.execute("DROP TABLE temp_order_reviews;")

    return con

if __name__ == "__main__":
    print("Setting up test database...")
    conn = setup_database()
    print("Star schema setup completed successfully!")
    print("Tables created:")
    for t in conn.execute("SHOW TABLES;").fetchall():
        print(f" - {t[0]}")
    conn.close()
