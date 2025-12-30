Setup untuk API POST
----------------------------

    Prequisite:
        - Install dependency PyJWT (https://pypi.org/project/PyJWT/)
        - Instal Modul x_gsi_web_api 
        - Install POSTMAN untuk Testing
        - add dbfilter in odoo.conf = nama_db yang digunakan (ex: TEST) // jika satu host multiple db

- Login ( untuk mendapatkan token akses ke API POST)
  - Add New Environments
     - url ==> contoh =  http://10.64.20.27:8095/
     - username ( username untuk login ke odoo )
     - password ( psswd dari username odoo)
     - token ( value kosongin saja )
  - POST Login
      - Bash URL  ==> {{url}}/api/v1/login/
      - Headers ==> Key = Content-Type || Value = application/json
      - Request Body 
       ```
          {
            "username":"{{username}}", 
            "password": "{{password}}"
          }
           ```
    
- POST Sale Order
  - Bash URL ==>  {{url}}/api/v1/post/sale-order/
  - Headers ==> 
       - Key = Content-Type || Value = application/json
       - Key = Authorization || Value = Bearer {{token}}
  - Request Body

   ```
        {
            "data": {
                "date_order": "2021-01-26",
                "customer_name": "Samsan Tech",
                "x_studio_agsi_order_id": "12345",
                "x_studio_order_type": "WEB1",
                "party_customer": "Xapiens",
                "journal_id": 7,
                "order_line": [
                    [
                        0,
                        0,
                        {
                            "product_id": 42,
                            "product_uom_qty": 2,
                            "price_unit": 1050000
                        }
                    ]
                ]
            }
        }
    ```