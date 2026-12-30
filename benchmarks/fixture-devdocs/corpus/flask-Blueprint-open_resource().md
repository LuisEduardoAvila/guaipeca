## flask.api.index#flask.Blueprint.open_resource

open_resource(resource, mode='rb')  
Open a resource file relative to root_path for reading. For example, if the file schema.sql is next to the file app.py where the Flask app is defined, it can be opened with: with app.open_resource("schema.sql") as f:
    conn.executescript(f.read())
  Parameters 
 
resource (str) – Path to the resource relative to root_path. 
mode (str) – Open the file in this mode. Only reading is supported, valid values are “r” (or “rt”) and “rb”.   Return type 
IO