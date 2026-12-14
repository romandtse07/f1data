-- External table for one lake table (<source>/<endpoint>), over its Parquet files in the lake.
-- Filled in by f1data.external_tables.bigquery_external_table_ddl. Columns come from
-- the Parquet files; the partition columns come from the year=/meeting_key=/session_key=
-- folders, listed in path order.
$create `$project.$dataset.$table`
WITH PARTITION COLUMNS ($partition_columns)
OPTIONS (
  format = 'PARQUET',
  uris = ['gs://$bucket/$prefix/*'],
  hive_partition_uri_prefix = 'gs://$bucket/$prefix',
  enable_list_inference = TRUE
);
