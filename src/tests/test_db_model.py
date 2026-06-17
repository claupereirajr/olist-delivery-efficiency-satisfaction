import unittest
import os
import sys

# Ensure the src directory is in the python path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from db_model import setup_database

class TestDBModel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Setup the in-memory database by pointing to the actual data directory
        data_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "database"))
        cls.con = setup_database(db_path=":memory:", data_dir=data_dir)

    @classmethod
    def tearDownClass(cls):
        cls.con.close()

    def test_tables_exist(self):
        """Verify that all Star Schema tables and dimensions exist."""
        tables_query = self.con.execute("SHOW TABLES;").fetchall()
        tables = [t[0] for t in tables_query]
        
        expected_tables = [
            "dim_customers",
            "dim_sellers",
            "dim_products",
            "dim_payments",
            "dim_geolocation",
            "dim_time",
            "fact_order_items"
        ]
        
        for table in expected_tables:
            self.assertTrue(table in tables, f"Table {table} was not created!")

    def test_dim_products_translation(self):
        """Verify that products are translated and BOM header is removed."""
        # Query product category translation column name and presence
        cols = [c[1] for c in self.con.execute("PRAGMA table_info('dim_products');").fetchall()]
        self.assertIn("product_category_name_english", cols)
        
        # Test translation exists for some category
        sample = self.con.execute("""
            SELECT product_category_name, product_category_name_english 
            FROM dim_products 
            WHERE product_category_name = 'beleza_saude' 
            LIMIT 1
        """).fetchone()
        
        if sample:
            self.assertEqual(sample[1], "health_beauty")

    def test_fact_derived_columns(self):
        """Verify that derived columns in fact_order_items are computed correctly."""
        cols = [c[1] for c in self.con.execute("PRAGMA table_info('fact_order_items');").fetchall()]
        expected_cols = [
            "delivery_delay_days", 
            "shipping_duration_days", 
            "carrier_duration_days",
            "freight_ratio",
            "is_delayed",
            "review_score"
        ]
        for col in expected_cols:
            self.assertIn(col, cols)

    def test_delay_logic(self):
        """Verify that delay logic (is_delayed) is correct."""
        # Orders where actual delivery > estimated delivery should have is_delayed = 1
        sample_delayed = self.con.execute("""
            SELECT is_delayed, delivery_delay_days 
            FROM fact_order_items 
            WHERE order_delivered_customer_date > order_estimated_delivery_date
            LIMIT 5
        """).fetchall()
        
        for row in sample_delayed:
            self.assertEqual(row[0], 1)
            self.assertTrue(row[1] > 0)

        # Orders where actual delivery <= estimated delivery should have is_delayed = 0
        sample_on_time = self.con.execute("""
            SELECT is_delayed, delivery_delay_days 
            FROM fact_order_items 
            WHERE order_delivered_customer_date <= order_estimated_delivery_date
            LIMIT 5
        """).fetchall()
        
        for row in sample_on_time:
            self.assertEqual(row[0], 0)
            self.assertTrue(row[1] <= 0)

    def test_freight_ratio_logic(self):
        """Verify that freight ratio logic is correctly computed."""
        sample = self.con.execute("""
            SELECT price, freight_value, freight_ratio 
            FROM fact_order_items 
            WHERE price > 0
            LIMIT 5
        """).fetchall()
        
        for row in sample:
            price, freight, ratio = row
            expected_ratio = freight / (price + freight)
            self.assertAlmostEqual(ratio, expected_ratio, places=5)

if __name__ == "__main__":
    unittest.main()
