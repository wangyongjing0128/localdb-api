SELECT
            CASE
                WHEN (SELECT COALESCE(SUM(gross_amount), 0)
                      FROM invoice
                      WHERE substr(report_date, 1, 7) = strftime('%Y-%m', 'now')) +
                     (SELECT COALESCE(SUM(gross_amount), 0)
                      FROM invoice2
                      WHERE substr(report_date, 1, 7) = strftime('%Y-%m', 'now')) = 0 THEN 0
                ELSE ROUND(
                                (SELECT COALESCE(SUM(gross_amount), 0)
                                 FROM invoice2
                                 WHERE substr(report_date, 1, 7) = strftime('%Y-%m', 'now')) * 100.0 /
                                ((SELECT COALESCE(SUM(gross_amount), 0)
                                  FROM invoice
                                  WHERE substr(report_date, 1, 7) = strftime('%Y-%m', 'now')) +
                                 (SELECT COALESCE(SUM(gross_amount), 0)
                                  FROM invoice2
                                  WHERE substr(report_date, 1, 7) = strftime('%Y-%m', 'now'))),
                                2)
                END as percentage_ratio
